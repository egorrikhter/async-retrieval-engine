from typing import BinaryIO
from uuid import UUID, uuid4

import httpx
import pytest
from arq.connections import ArqRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.queue import PROCESS_DOCUMENT_TASK, get_arq_pool
from app.core.storage import StorageClient, get_storage
from app.main import app
from app.models import Documents, Status


async def test_file_upload(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    minio_client: StorageClient,
    arq_pool: ArqRedis,
) -> None:
    tenant_id = uuid4()
    file_name = "test.txt"
    file_content = b"hello RAG world!"
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={"file": (file_name, file_content, file_mime_type)},
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "pending"
    document_id = data["document_id"]
    doc = await db_session.get(Documents, UUID(document_id))
    source_path = f"tenants/{tenant_id}/documents/{document_id}.txt"
    assert doc is not None
    assert doc.status == Status.PENDING
    assert doc.tenant_id == tenant_id
    assert doc.source_path == source_path
    assert doc.file_type == file_mime_type
    obj = await minio_client.s3_client.get_object(Bucket="test-bucket", Key=source_path)
    assert await obj["Body"].read() == file_content
    jobs = await arq_pool.queued_jobs()
    assert len(jobs) == 1
    assert jobs[0].function == PROCESS_DOCUMENT_TASK
    assert jobs[0].args == (document_id,)


async def test_zero_bytes_file(
    api_client: httpx.AsyncClient,
) -> None:
    tenant_id = uuid4()
    file_name = "test_empty.txt"
    file_content = b""
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 400


async def test_invalid_mime_type(
    api_client: httpx.AsyncClient,
) -> None:
    tenant_id = uuid4()
    file_name = "test_invalie_mime_type.pdf"
    file_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 16
    file_mime_type = "application/pdf"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 415


async def test_file_max_size_limit(
    api_client: httpx.AsyncClient,
) -> None:
    settings = get_settings()
    modified_settings = settings.model_copy(update={"app_max_file_size_bytes": 10})
    app.dependency_overrides[get_settings] = lambda: modified_settings
    tenant_id = uuid4()
    file_name = "test_size_limit.txt"
    file_content = b"a" * 11
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 413


async def test_enqueue_failed(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    minio_client: StorageClient,
) -> None:
    class FailingClient:
        async def enqueue_job(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("simulated failure in queue")

    app.dependency_overrides[get_arq_pool] = lambda: FailingClient()

    tenant_id = uuid4()
    file_name = "test_delete.txt"
    file_content = b"hello"
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 503

    doc = (
        await db_session.execute(
            select(Documents).where(Documents.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()

    assert doc is None
    minio_response = await minio_client.s3_client.list_objects_v2(
        Bucket="test-bucket", Prefix=f"tenants/{tenant_id}/"
    )

    result = minio_response.get("Contents", [])
    assert result == []


async def test_failed_upload(
    api_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    class FailingStorage:
        async def upload(self, s3_key: str, mime_type: str, file_obj: BinaryIO) -> None:
            raise RuntimeError("simulated failure in storage")

    app.dependency_overrides[get_storage] = lambda: FailingStorage()

    tenant_id = uuid4()
    file_name = "test_delete.txt"
    file_content = b"hello"
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 503

    doc = (
        await db_session.execute(
            select(Documents).where(Documents.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()

    assert doc is None


async def test_failed_commit(
    monkeypatch: pytest.MonkeyPatch,
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    minio_client: StorageClient,
) -> None:
    async def broken_commit() -> None:
        raise RuntimeError("commit is failed")

    monkeypatch.setattr(db_session, "commit", broken_commit)

    tenant_id = uuid4()
    file_name = "test_delete.txt"
    file_content = b"hello"
    file_mime_type = "text/plain"
    response = await api_client.post(
        "/api/v1/documents",
        files={
            "file": (file_name, file_content, file_mime_type),
        },
        data={"tenant_id": str(tenant_id)},
    )
    assert response.status_code == 503

    minio_response = await minio_client.s3_client.list_objects_v2(
        Bucket="test-bucket", Prefix=f"tenants/{tenant_id}/"
    )

    result = minio_response.get("Contents", [])
    assert result == []
