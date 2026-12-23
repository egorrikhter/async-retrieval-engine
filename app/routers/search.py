import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import and_, select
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

    distance_col = Chunks.embedding.cosine_distance(query_vec[0]).label("distance")

    stmt = (
        select(Chunks, Documents, distance_col)
        .join(
            Documents,
            and_(
                Chunks.document_id == Documents.document_id,
                Chunks.tenant_id == Documents.tenant_id,
            ),
        )
        .where(
            Chunks.is_deleted.is_(False),
            Documents.status == Status.READY,
            Chunks.tenant_id == tenant_id,
            Documents.deleted_at.is_(None),
        )
    )

    file_type = request_data.file_type
    if file_type is not None:
        stmt = stmt.where(Documents.file_type == file_type)

    document_id = request_data.document_id
    if document_id is not None:
        stmt = stmt.where(Chunks.document_id == document_id)

    top_k = request_data.top_k

    stmt = stmt.order_by(distance_col).limit(top_k)

    rows = (await database.execute(stmt)).all()

    url_cache: dict[str, str] = {}
    results: list[SearchResultItem] = []
    for chunk, doc, dist in rows:
        if doc.source_path not in url_cache:
            url = await storage_client.generate_presigned_url(
                doc.source_path,
                expires_in=settings.app_minio_presigned_url_expires_seconds,
            )
            url_cache[doc.source_path] = url
        results.append(
            SearchResultItem(
                chunk_id=chunk.chunk_id,
                document_id=doc.document_id,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                distance=dist,
                file_type=doc.file_type,
                meta_data=doc.meta_data,
                created_at=doc.created_at,
                download_url=url_cache[doc.source_path],
            )
        )

    return SearchResponse(results=results)
