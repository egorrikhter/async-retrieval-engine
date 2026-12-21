import asyncio
import logging
import os
from typing import Annotated, BinaryIO
from uuid import UUID, uuid4

import magic
from arq.connections import ArqRedis
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
    status,
)
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_db_session
from app.core.queue import PROCESS_DOCUMENT_TASK, get_arq_pool
from app.core.storage import StorageClient, get_storage
from app.models import Documents, Status
from app.schemas import DocumentStatusResponse, DocumentUploadResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/documents", tags=["Documents"])


MIME_TYPES: dict[str, str] = {
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/markdown": "md",
}


def _get_file_size(file: BinaryIO) -> int:
    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    return size


@router.post(
    "", status_code=status.HTTP_202_ACCEPTED, response_model=DocumentUploadResponse
)
async def post_document(
    file: Annotated[UploadFile, File()],
    tenant_id: Annotated[UUID, Form()],
    storage: Annotated[StorageClient, Depends(get_storage)],
    database: Annotated[AsyncSession, Depends(get_db_session)],
    arq: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> DocumentUploadResponse:
    file_size = file.size
    if file_size is None:
        file_size = await asyncio.to_thread(_get_file_size, file.file)

    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An empty file has been sent.",
        )

    if file_size > settings.app_max_file_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="File size exceeds the allowable limit.",
        )

    file_header = await file.read(2048)
    await file.seek(0)
    detected_mime = await asyncio.to_thread(magic.from_buffer, file_header, True)

    file_ext = MIME_TYPES.get(detected_mime)
    if file_ext is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="File type not supported.",
        )

    document_id = uuid4()

    s3_key = f"tenants/{tenant_id}/documents/{document_id}.{file_ext}"

    try:
        await storage.upload(file_obj=file.file, s3_key=s3_key, mime_type=detected_mime)
    except Exception as exc:
        logger.exception("Storage write failed for the item %s", document_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable. Please try again later.",
        ) from exc

    doc = Documents(
        document_id=document_id,
        source_path=s3_key,
        file_type=detected_mime,
        tenant_id=tenant_id,
    )
    database.add(doc)

    try:
        await database.commit()
    except Exception as exc:
        logger.exception("Database write failed for the item %s", document_id)
        try:
            await database.rollback()
        except Exception:
            logger.exception("Attempt to roll back transaction failed")
        try:
            await storage.delete(s3_key)
        except Exception:
            logger.exception("Attempt to delete a file %s from storage failed", s3_key)

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable. Please try again later.",
        ) from exc

    try:
        await arq.enqueue_job(
            PROCESS_DOCUMENT_TASK, str(document_id), _job_id=str(document_id)
        )
    except Exception as exc:
        logger.exception("Failed to queue the task for the item %s", document_id)
        try:
            await database.execute(
                delete(Documents).where(Documents.document_id == document_id)
            )
            await database.commit()
        except Exception:
            logger.exception(
                "Attempt to delete write %s from database failed", document_id
            )
        try:
            await storage.delete(s3_key)
        except Exception:
            logger.exception("Attempt to delete a file %s from storage failed", s3_key)

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable. Please try again later.",
        ) from exc

    logger.info("The %s task and %s task is queued", document_id, tenant_id)
    return DocumentUploadResponse(document_id=document_id, status=Status.PENDING)


@router.get("/{document_id}", response_model=DocumentStatusResponse)
async def get_document_status(
    document_id: UUID,
    tenant_id: Annotated[UUID, Header(alias="X-Tenant-ID")],
    database: Annotated[AsyncSession, Depends(get_db_session)],
) -> DocumentStatusResponse:

    doc = (
        await database.execute(
            select(Documents).where(
                Documents.document_id == document_id,
                Documents.tenant_id == tenant_id,
                Documents.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found."
        )

    return DocumentStatusResponse.model_validate(doc)
