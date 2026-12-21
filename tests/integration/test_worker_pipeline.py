import asyncio
import logging
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
import respx
from arq import Retry
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import worker
from app.core.config import get_settings
from app.core.embeddings import EmbeddingClient
from app.core.storage import StorageClient
from app.models import Chunks, Documents, Status
from app.worker import WorkerSettings, process_document

API_KEY: SecretStr = SecretStr("fake_api_key")


def _make_client(
    base_url: str = "https://api.example.com/v1",
    api_key: SecretStr = API_KEY,
    model: str = "fake_model",
    dimensions: int = 1536,
    batch_size: int = 32,
    max_retries: int = 3,
    timeout_seconds: float = 3.0,
    backoff_base_seconds: float = 0.01,
) -> EmbeddingClient:
    embedding_client = EmbeddingClient(
        base_url=base_url,
        api_key=api_key,
        model=model,
        dimensions=dimensions,
        batch_size=batch_size,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
        backoff_base_seconds=backoff_base_seconds,
    )
    return embedding_client


async def test_working(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )
    document_id = uuid4()
    tenant_id = uuid4()

    await minio_client.ensure_bucket()
    file_obj = BytesIO(b"some bytes")
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    await minio_client.upload(s3_key=s3_key, file_obj=file_obj, mime_type=mime_type)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )
    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 1
    async with session_factory() as session:
        ready_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert ready_doc is not None
    assert ready_doc.status == Status.READY
    async with session_factory() as session:
        chunk = (
            await session.execute(
                select(Chunks).where(Chunks.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert chunk is not None
    assert chunk.chunk_index == 0
    assert chunk.embedding == [0.5] * 1536
    assert chunk.content == file_obj.getvalue().decode("utf-8")
    assert chunk.tenant_id == ready_doc.tenant_id


async def test_idempotence(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )
    document_id = uuid4()
    tenant_id = uuid4()
    file_obj = BytesIO(b"some bytes")
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
        status=Status.IN_WORK,
    )
    chunk = Chunks(
        document_id=document_id,
        chunk_index=0,
        embedding=[0.5] * 1536,
        tenant_id=tenant_id,
        content="existing content",
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()
        session.add(chunk)
        await session.commit()

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, file_obj=file_obj, mime_type=mime_type)

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        ctx["job_try"] = 2
        await process_document(ctx, str(document_id))

    async with session_factory() as session:
        ready_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
        chunks = (
            (
                await session.execute(
                    select(Chunks).where(Chunks.document_id == document_id)
                )
            )
            .scalars()
            .all()
        )
    assert route.call_count == 1
    assert len(chunks) == 1
    assert ready_doc is not None
    assert ready_doc.status == Status.READY
    assert chunks[0].content == "existing content"


@pytest.mark.parametrize("status", [Status.READY, Status.FAILED])
async def test_skip_complete_doc(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
    status: Status,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )
    document_id = uuid4()
    tenant_id = uuid4()
    file_obj = BytesIO(b"some bytes")
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
        status=status,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, file_obj=file_obj, mime_type=mime_type)

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 0
    async with session_factory() as session:
        check_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert check_doc is not None
    assert check_doc.status == status


async def test_non_exists_file(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )
    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )
    await minio_client.ensure_bucket()
    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 0
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED


async def test_empty_file(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )
    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"    ")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 0
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED


async def test_embedding_api_error(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(400)
    )
    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"some bytes")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client() as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 1
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED


async def test_transient_error_retries(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(500)
    )
    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"some bytes")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client(max_retries=0) as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        ctx["job_try"] = 1
        with pytest.raises(Retry):
            await process_document(ctx, str(document_id))

    assert route.call_count == 1
    async with session_factory() as session:
        work_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert work_doc is not None
    assert work_doc.status == Status.IN_WORK


async def test_transient_error_marks_failed_on_last_try(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(500)
    )
    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"some bytes")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
        status=Status.IN_WORK,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client(max_retries=0) as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        ctx["job_try"] = WorkerSettings.max_tries
        await process_document(ctx, str(document_id))

    assert route.call_count == 1
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED


async def test_unexpected_exception(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * 1536}]}
        )
    )

    def _raise_exception(_data: bytes, _file_type: str) -> str:
        raise RuntimeError("test_exception")

    monkeypatch.setattr(worker, "extract_text", _raise_exception)

    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"some bytes")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client(max_retries=0) as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        await process_document(ctx, str(document_id))

    assert route.call_count == 0
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED


async def test_timeout_error(
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: StorageClient,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def slow_response(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return httpx.Response(200, json={"ok": True})

    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        side_effect=slow_response
    )
    settings = get_settings()
    fake_settings = settings.model_copy(
        update={"app_worker_processing_timeout_seconds": 0.05}
    )
    monkeypatch.setattr(worker, "settings", fake_settings)

    document_id = uuid4()
    tenant_id = uuid4()
    mime_type = "text/plain"
    s3_key = f"{document_id}.txt"
    file_obj = BytesIO(b"some bytes")

    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key=s3_key, mime_type=mime_type, file_obj=file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=s3_key,
        file_type=mime_type,
    )

    async with session_factory() as session:
        session.add(doc)
        await session.commit()

    async with _make_client(max_retries=0) as embedding_client:
        ctx: dict[str, object] = {}
        ctx["session_factory"] = session_factory
        ctx["minio"] = minio_client
        ctx["embedding"] = embedding_client
        with caplog.at_level(logging.ERROR):
            await process_document(ctx, str(document_id))

    assert route.call_count == 0
    async with session_factory() as session:
        failed_doc = (
            await session.execute(
                select(Documents).where(Documents.document_id == document_id)
            )
        ).scalar_one_or_none()
    assert failed_doc is not None
    assert failed_doc.status == Status.FAILED
    assert "TimeoutError" in caplog.text
