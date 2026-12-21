import datetime
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Documents, Status


@pytest.mark.parametrize(
    "doc_status", [Status.PENDING, Status.FAILED, Status.IN_WORK, Status.READY]
)
async def test_valid_get_response(
    api_client: httpx.AsyncClient, db_session: AsyncSession, doc_status: Status
) -> None:
    document_id = uuid4()
    source_path = "test_path"
    file_type = "txt"
    tenant_id = uuid4()
    doc = Documents(
        document_id=document_id,
        source_path=source_path,
        file_type=file_type,
        tenant_id=tenant_id,
        status=doc_status,
    )
    db_session.add(doc)
    await db_session.commit()
    response = await api_client.get(
        f"/api/v1/documents/{document_id}",
        headers={"X-Tenant-ID": str(tenant_id)},
    )
    assert response.status_code == 200
    assert response.json()["status"] == doc.status
    data = response.json()
    assert doc.document_id == UUID(data["document_id"])
    assert doc.file_type == data["file_type"]
    assert "source_path" not in data
    assert "created_at" in data
    assert "tenant_id" not in data


async def test_not_found_non_exists(
    api_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    document_id = uuid4()
    tenant_id = uuid4()
    response = await api_client.get(
        f"/api/v1/documents/{document_id}", headers={"X-Tenant-ID": str(tenant_id)}
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found."


async def test_deleted(api_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    document_id = uuid4()
    tenant_id = uuid4()
    source_path = "test"
    file_type = "txt"
    deleted_at = datetime.datetime.now(datetime.UTC)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=source_path,
        file_type=file_type,
        deleted_at=deleted_at,
    )
    db_session.add(doc)
    await db_session.commit()

    response = await api_client.get(
        f"/api/v1/documents/{document_id}", headers={"X-Tenant-ID": str(tenant_id)}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found."
    assert doc.deleted_at == deleted_at


async def test_foreign_tenant_id(
    api_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    document_id = uuid4()
    tenant_id = uuid4()
    source_path = "test"
    file_type = "txt"

    foreing_tenant_id = uuid4()

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        source_path=source_path,
        file_type=file_type,
    )
    db_session.add(doc)
    await db_session.commit()

    response = await api_client.get(
        f"/api/v1/documents/{document_id}",
        headers={"X-Tenant-ID": str(foreing_tenant_id)},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found."
    assert doc.tenant_id != foreing_tenant_id


async def test_absence_tenant_id(
    api_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    document_id = uuid4()

    response = await api_client.get(f"/api/v1/documents/{document_id}")

    assert response.status_code == 422


async def test_invalid_uuid(
    api_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant_id = uuid4()
    response = await api_client.get(
        "/api/v1/documents/not-uuid", headers={"X-Tenant-ID": str(tenant_id)}
    )

    assert response.status_code == 422
