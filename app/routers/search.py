import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import Select, and_, false, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_db_session
from app.core.embeddings import (
    EmbeddingClient,
    EmbeddingsPermanentError,
    EmbeddingsTransientError,
    get_embeddings,
)
from app.core.storage import StorageClient, get_storage
from app.models import Chunks, Documents, Status
from app.schemas import SearchRequest, SearchResponse, SearchResultItem

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/search", tags=["Search"])


def build_search_query(
    tenant_id: UUID,
    query_vec: list[float],
    top_k: int,
    file_type: str | None = None,
    document_id: UUID | None = None,
) -> Select[int, UUID, int, str, float, str, dict[str, object], datetime, str]:
    base_stmt = (
        select(
            Chunks.chunk_id,
            Chunks.chunk_index,
            Chunks.content,
            Chunks.embedding,
            Documents.document_id,
            Documents.file_type,
            Documents.meta_data,
            Documents.created_at,
            Documents.source_path,
        )
        .join(
            Documents,
            and_(
                Chunks.document_id == Documents.document_id,
                Chunks.tenant_id == Documents.tenant_id,
            ),
        )
        .where(
            Chunks.is_deleted == false(),
            Documents.status == Status.READY,
            Chunks.tenant_id == tenant_id,
            Documents.deleted_at.is_(None),
        )
    )

    if file_type is not None:
        base_stmt = base_stmt.where(Documents.file_type == file_type)

    if document_id is not None:
        base_stmt = base_stmt.where(Chunks.document_id == document_id)

    filtered = base_stmt.cte("filtered").prefix_with("MATERIALIZED")

    distance_col = filtered.c.embedding.cosine_distance(query_vec).label("distance")

    stmt = (
        select(
            filtered.c.chunk_id,
            filtered.c.document_id,
            filtered.c.chunk_index,
            filtered.c.content,
            distance_col,
            filtered.c.file_type,
            filtered.c.meta_data,
            filtered.c.created_at,
            filtered.c.source_path,
        )
        .order_by(distance_col)
        .limit(top_k)
    )

    return stmt


@router.post("", response_model=SearchResponse)
async def search(
    tenant_id: Annotated[UUID, Header(alias="X-Tenant-ID")],
    database: Annotated[AsyncSession, Depends(get_db_session)],
    embedding_client: Annotated[EmbeddingClient, Depends(get_embeddings)],
    storage_client: Annotated[StorageClient, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
    request_data: SearchRequest,
) -> SearchResponse:

    query: list[str] = [request_data.query]

    try:
        query_vec = await embedding_client.embed_texts(query)
    except EmbeddingsPermanentError as exc:
        logger.exception(
            "A persistent error occurred while retrieving "
            "the search query embedding for tenant_id %s.",
            tenant_id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Embedding service failed."
        ) from exc
    except EmbeddingsTransientError as exc:
        logger.warning(
            "A temporary error occurred while retrieving "
            "the search query embedding for tenant_id %s",
            tenant_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Embedding service is temporarily unavailable.",
        ) from exc

    stmt = build_search_query(
        tenant_id=tenant_id,
        query_vec=query_vec[0],
        top_k=request_data.top_k,
        file_type=request_data.file_type,
        document_id=request_data.document_id,
    )

    rows = (await database.execute(stmt)).all()

    url_cache: dict[str, str] = {}
    results: list[SearchResultItem] = []
    for row in rows:
        if row.source_path not in url_cache:
            url = await storage_client.generate_presigned_url(
                row.source_path,
                expires_in=settings.app_minio_presigned_url_expires_seconds,
            )
            url_cache[row.source_path] = url
        results.append(
            SearchResultItem(
                chunk_id=row.chunk_id,
                document_id=row.document_id,
                chunk_index=row.chunk_index,
                content=row.content,
                distance=row.distance,
                file_type=row.file_type,
                meta_data=row.meta_data,
                created_at=row.created_at,
                download_url=url_cache[row.source_path],
            )
        )

    return SearchResponse(results=results)
