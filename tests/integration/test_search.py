from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import StorageClient
from app.models import Chunks, Documents, Status
from app.routers.search import build_search_query
from tests.conftest import TEST_EMBEDDINGS_BASE_URL


def _create_embedding(x: float, y: float) -> list[float]:
    return [x, y] + [0.0] * 1534


async def test_search(
    api_client: httpx.AsyncClient,
    minio_client: StorageClient,
    db_session: AsyncSession,
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.post(f"{TEST_EMBEDDINGS_BASE_URL}/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": _create_embedding(1.0, 0.0)}]}
        )
    )

    _ = respx_mock.route(host="test").pass_through()
    _ = respx_mock.route(host="localhost").pass_through()
    _ = respx_mock.route(host="127.0.0.1").pass_through()

    document_id = uuid4()
    tenant_id = uuid4()

    file_obj = BytesIO(b"test_happy_path")
    s3_key = f"{document_id}.txt"
    mime_type = "text/plain"
    await minio_client.ensure_bucket()
    await minio_client.upload(s3_key, mime_type, file_obj)

    doc = Documents(
        document_id=document_id,
        tenant_id=tenant_id,
        file_type=mime_type,
        source_path=s3_key,
        status=Status.READY,
        meta_data={"source": "manual"},
    )
    db_session.add(doc)
    await db_session.flush()

    first_chunk = Chunks(
        document_id=document_id,
        content="test_happy_path",
        chunk_index=0,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=tenant_id,
    )

    second_chunk = Chunks(
        document_id=document_id,
        content="test_happy_path2",
        chunk_index=1,
        embedding=_create_embedding(0.7, 0.7),
        tenant_id=tenant_id,
    )

    db_session.add(first_chunk)
    await db_session.flush()
    db_session.add(second_chunk)
    await db_session.commit()

    response = await api_client.post(
        "/api/v1/search",
        json={"query": "test_search_request", "top_k": 5},
        headers={"X-Tenant-ID": str(tenant_id)},
    )

    assert response.status_code == 200
    data = response.json()["results"]
    assert len(data) == 2

    assert data[0]["distance"] < data[1]["distance"]
    assert [item["content"] for item in data] == [
        second_chunk.content,
        first_chunk.content,
    ]
    assert [item["meta_data"] for item in data] == [doc.meta_data, doc.meta_data]
    assert [item["chunk_id"] for item in data] == [
        second_chunk.chunk_id,
        first_chunk.chunk_id,
    ]
    assert [item["file_type"] for item in data] == [doc.file_type, doc.file_type]
    assert [item["document_id"] for item in data] == [
        str(document_id),
        str(document_id),
    ]
    assert [item["chunk_index"] for item in data] == [
        second_chunk.chunk_index,
        first_chunk.chunk_index,
    ]
    assert data[0]["download_url"] == data[1]["download_url"]

    url = data[0]["download_url"]

    async with httpx.AsyncClient() as client:
        download_resp = await client.get(url=url)

    assert download_resp.status_code == 200
    assert download_resp.content == file_obj.getvalue()


async def test_search_filters_and_top_k(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.post(f"{TEST_EMBEDDINGS_BASE_URL}/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": _create_embedding(1.0, 0.0)}]}
        )
    )

    _ = respx_mock.route(host="test").pass_through()
    _ = respx_mock.route(host="localhost").pass_through()
    _ = respx_mock.route(host="127.0.0.1").pass_through()

    document_id_txt = uuid4()
    tenant_id = uuid4()

    s3_key_txt = f"{document_id_txt}.txt"
    mime_type_txt = "text/plain"

    doc_txt = Documents(
        document_id=document_id_txt,
        tenant_id=tenant_id,
        file_type=mime_type_txt,
        source_path=s3_key_txt,
        status=Status.READY,
    )
    db_session.add(doc_txt)
    await db_session.flush()

    document_id_pdf = uuid4()
    s3_key_pdf = f"{document_id_pdf}.pdf"
    mime_type_pdf = "application/pdf"

    doc_pdf = Documents(
        document_id=document_id_pdf,
        tenant_id=tenant_id,
        file_type=mime_type_pdf,
        source_path=s3_key_pdf,
        status=Status.READY,
    )
    db_session.add(doc_pdf)
    await db_session.flush()

    txt_doc_chunk = Chunks(
        document_id=document_id_txt,
        content="txt_chunk",
        chunk_index=0,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=tenant_id,
    )

    pdf_doc_chunk = Chunks(
        document_id=document_id_pdf,
        content="pdf_chunk",
        chunk_index=0,
        embedding=_create_embedding(0.7, 0.7),
        tenant_id=tenant_id,
    )

    db_session.add(txt_doc_chunk)
    await db_session.flush()
    db_session.add(pdf_doc_chunk)
    await db_session.commit()

    top_k_response = await api_client.post(
        "/api/v1/search",
        json={"query": "test_search_request", "top_k": 1},
        headers={"X-Tenant-ID": str(tenant_id)},
    )

    assert top_k_response.status_code == 200
    assert len(top_k_response.json()["results"]) == 1
    assert top_k_response.json()["results"][0]["content"] == pdf_doc_chunk.content

    doc_pdf_chunks_resp = await api_client.post(
        "/api/v1/search",
        json={
            "query": "test_search_request",
            "top_k": 5,
            "document_id": str(doc_pdf.document_id),
        },
        headers={"X-Tenant-ID": str(tenant_id)},
    )

    assert doc_pdf_chunks_resp.status_code == 200
    assert len(doc_pdf_chunks_resp.json()["results"]) == 1
    assert doc_pdf_chunks_resp.json()["results"][0]["content"] == pdf_doc_chunk.content

    file_type_resp = await api_client.post(
        "/api/v1/search",
        json={"query": "test_search_request", "top_k": 5, "file_type": mime_type_txt},
        headers={"X-Tenant-ID": str(tenant_id)},
    )

    assert file_type_resp.status_code == 200
    assert len(file_type_resp.json()["results"]) == 1
    assert file_type_resp.json()["results"][0]["file_type"] == doc_txt.file_type


async def test_search_excludes_foreign_deleted_and_unready(
    api_client: httpx.AsyncClient,
    respx_mock: respx.MockRouter,
    db_session: AsyncSession,
) -> None:
    respx_mock.post(f"{TEST_EMBEDDINGS_BASE_URL}/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": _create_embedding(1.0, 0.0)}]}
        )
    )

    _ = respx_mock.route(host="test").pass_through()
    _ = respx_mock.route(host="localhost").pass_through()
    _ = respx_mock.route(host="127.0.0.1").pass_through()

    valid_document_id = uuid4()
    valid_tenant_id = uuid4()
    valid_s3_key = "valid-doc"
    valid_mime_type = "plain/text"

    valid_doc = Documents(
        document_id=valid_document_id,
        tenant_id=valid_tenant_id,
        source_path=valid_s3_key,
        file_type=valid_mime_type,
        status=Status.READY,
    )
    doc_foreign_tenant_id = Documents(
        document_id=uuid4(),
        tenant_id=uuid4(),
        file_type="application/pdf",
        source_path="foreign-doc",
        status=Status.READY,
    )
    deleted_doc = Documents(
        document_id=uuid4(),
        tenant_id=valid_tenant_id,
        file_type="text/markdown",
        source_path="deleted_doc",
        deleted_at=datetime.now(UTC),
        status=Status.READY,
    )
    db_session.add_all([valid_doc, doc_foreign_tenant_id, deleted_doc])
    await db_session.flush()

    valid_chunk = Chunks(
        document_id=valid_doc.document_id,
        content="valid_chunk",
        chunk_index=0,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=valid_tenant_id,
    )

    deleted_chunk = Chunks(
        document_id=valid_doc.document_id,
        content="deleted_chunk",
        chunk_index=1,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=valid_tenant_id,
        is_deleted=True,
    )

    foreign_chunk = Chunks(
        document_id=doc_foreign_tenant_id.document_id,
        content="foreign_chunk",
        chunk_index=2,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=doc_foreign_tenant_id.tenant_id,
    )

    chunk_deleted_doc = Chunks(
        document_id=deleted_doc.document_id,
        content="for deleted doc",
        chunk_index=3,
        embedding=_create_embedding(0.0, 0.1),
        tenant_id=deleted_doc.tenant_id,
    )

    db_session.add_all([valid_chunk, deleted_chunk, foreign_chunk, chunk_deleted_doc])
    await db_session.commit()
    i = 3
    for st in (Status.PENDING, Status.IN_WORK, Status.FAILED):
        i += 1
        doc = Documents(
            document_id=uuid4(),
            tenant_id=valid_tenant_id,
            source_path=f"{st} document",
            file_type="plain/text",
            status=st,
        )
        db_session.add(doc)
        await db_session.flush()
        chunk = Chunks(
            document_id=doc.document_id,
            content=f"{st} chunk",
            chunk_index=i,
            embedding=_create_embedding(0.0, 0.1),
            tenant_id=doc.tenant_id,
        )
        db_session.add(chunk)
        await db_session.commit()

    response = await api_client.post(
        "/api/v1/search",
        json={
            "query": "test_search_request",
            "top_k": 10,
        },
        headers={"X-Tenant-ID": str(valid_tenant_id)},
    )

    assert response.status_code == 200
    assert len(response.json()["results"]) == 1
    assert response.json()["results"][0]["content"] == valid_chunk.content


async def test_search_empty_results(
    api_client: httpx.AsyncClient,
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.post(f"{TEST_EMBEDDINGS_BASE_URL}/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": _create_embedding(1.0, 0.0)}]}
        )
    )

    _ = respx_mock.route(host="test").pass_through()

    response = await api_client.post(
        "/api/v1/search",
        json={"query": "test_search_request", "top_k": 5},
        headers={"X-Tenant-ID": str(uuid4())},
    )

    assert response.status_code == 200
    assert response.json()["results"] == []


@pytest.mark.parametrize(
    ("provider_status", "expected_status"), ((503, 503), (400, 502))
)
async def test_search_embedding_errors(
    api_client: httpx.AsyncClient,
    respx_mock: respx.MockRouter,
    provider_status: int,
    expected_status: int,
) -> None:
    respx_mock.post(f"{TEST_EMBEDDINGS_BASE_URL}/embeddings").mock(
        return_value=httpx.Response(
            provider_status,
            json={"error": "secret-upstream-error"},
        )
    )

    _ = respx_mock.route(host="test").pass_through()

    response = await api_client.post(
        "/api/v1/search",
        json={"query": "test_search_request", "top_k": 5},
        headers={"X-Tenant-ID": str(uuid4())},
    )

    assert response.status_code == expected_status
    assert "secret-upstream-error" not in response.text


VALID_HEADER = {"X-Tenant-ID": str(uuid4())}


@pytest.mark.parametrize(
    ("payload", "headers"),
    [
        ({"query": ""}, VALID_HEADER),
        ({"query": "   "}, VALID_HEADER),
        ({"query": "some query", "top_k": 0}, VALID_HEADER),
        ({"query": "some query", "top_k": 51}, VALID_HEADER),
        ({"query": "some query", "top_k": 5}, {}),
    ],
)
async def test_search_validation_errors(
    api_client: httpx.AsyncClient, payload: dict[str, object], headers: dict[str, str]
) -> None:
    response = await api_client.post("/api/v1/search", json=payload, headers=headers)

    assert response.status_code == 422


async def test_search_query_uses_btree_prefiltering(
    db_session: AsyncSession,
) -> None:

    tenant_id = uuid4()
    top_k = 5
    stmt = build_search_query(
        tenant_id=tenant_id, query_vec=_create_embedding(1.0, 0.0), top_k=top_k
    )

    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    compiled = stmt.compile(
        dialect=db_session.get_bind().dialect, compile_kwargs={"literal_binds": True}
    )
    plan_rows = (await db_session.execute(text(f"EXPLAIN {compiled}"))).scalars().all()
    plan_text = "\n".join(plan_rows)

    assert "idx_tenant_id" in plan_text
    assert "idx_chunks_embeddings" not in plan_text
    assert "CTE Scan on filtered" in plan_text
