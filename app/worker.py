import asyncio
import logging
from contextlib import AsyncExitStack
from typing import cast
from uuid import UUID

from arq import Retry
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.database import create_session_factory
from app.core.embeddings import (
    EmbeddingClient,
    EmbeddingsPermanentError,
    EmbeddingsTransientError,
)
from app.core.queue import create_redis_settings
from app.core.storage import StorageClient, StorageObjectNotFoundError
from app.models import Chunks, Documents, Status
from app.services.chunking import TextExtractionError, chunk_text, extract_text

settings = get_settings()
redis_settings = create_redis_settings(
    host=settings.app_redis_host,
    port=settings.app_redis_port,
    database=settings.app_redis_db,
    password=settings.app_redis_password.get_secret_value()
    if settings.app_redis_password is not None
    else None,
)

logger = logging.getLogger(__name__)


async def _make_failed(
    session_factory: async_sessionmaker[AsyncSession], document_uuid: UUID
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(Documents)
            .where(Documents.document_id == document_uuid)
            .values(status=Status.FAILED)
        )
        await session.commit()


async def startup(ctx: dict[str, object]) -> None:
    stack = AsyncExitStack()

    try:
        async_engine, session_factory = create_session_factory(
            settings.db_url,
            settings.db_pool_size,
            settings.db_max_overflow,
            settings.db_pool_timeout,
            settings.db_pool_recycle,
            settings.db_pool_pre_ping,
        )
        stack.push_async_callback(async_engine.dispose)

        minio_client = await stack.enter_async_context(
            StorageClient(
                endpoint_url=settings.minio_endpoint,
                access_key=settings.app_minio_root_user,
                secret_key=settings.app_minio_root_password,
                bucket=settings.app_minio_bucket,
                connect_timeout=settings.app_minio_connect_timeout,
                read_timeout=settings.app_minio_read_timeout,
                max_pool_connections=settings.app_minio_max_pool_connections,
                region_name=settings.app_minio_region_name,
            )
        )

        embedding_client = await stack.enter_async_context(
            EmbeddingClient(
                api_key=settings.app_embeddings_api_key,
                base_url=settings.app_embeddings_base_url,
                model=settings.app_embeddings_model,
                dimensions=settings.app_embeddings_dimensions,
                batch_size=settings.app_embeddings_batch_size,
                timeout_seconds=settings.app_embeddings_timeout_seconds,
                max_retries=settings.app_embeddings_max_retries,
                backoff_base_seconds=settings.app_embeddings_backoff_base_seconds,
            )
        )
    except Exception:
        await stack.aclose()
        raise

    ctx["stack"] = stack
    ctx["session_factory"] = session_factory
    ctx["minio"] = minio_client
    ctx["embedding"] = embedding_client


async def shutdown(ctx: dict[str, object]) -> None:
    stack = ctx.get("stack")
    if isinstance(stack, AsyncExitStack):
        await stack.aclose()


async def process_document(ctx: dict[str, object], document_id: str) -> None:
    try:
        document_uuid = UUID(document_id)
    except ValueError:
        logger.error("Error when converting %s in UUID.", document_id)
        return

    session_factory = ctx.get("session_factory")
    if not isinstance(session_factory, async_sessionmaker):
        raise RuntimeError("Session factory not initialized in the startup worker.")

    session_factory = cast(async_sessionmaker[AsyncSession], session_factory)
    job_try = ctx.get("job_try", 1)

    if not isinstance(job_try, int):
        raise RuntimeError("Job try is invalid in startup worker.")

    expected_status = Status.PENDING if job_try == 1 else Status.IN_WORK

    async with session_factory() as session:
        result = await session.execute(
            update(Documents)
            .where(
                Documents.document_id == document_uuid,
                Documents.deleted_at.is_(None),
                Documents.status == expected_status,
            )
            .values(status=Status.IN_WORK)
            .returning(Documents)
        )
        document = result.scalar_one_or_none()
        if document is None:
            logger.info("Document with %s not found.", document_uuid)
            return

        await session.commit()

    minio_client = ctx.get("minio")
    if not isinstance(minio_client, StorageClient):
        raise RuntimeError("Storage client not inititalized in the startup worker.")

    embedding_client = ctx.get("embedding")
    if not isinstance(embedding_client, EmbeddingClient):
        raise RuntimeError("Embedding client not initialized in the startup worker.")

    try:
        async with asyncio.timeout(settings.app_worker_processing_timeout_seconds):
            file_bytes = await minio_client.download(document.source_path)
            texts = await asyncio.to_thread(
                extract_text, file_bytes, document.file_type
            )
            chunks = await asyncio.to_thread(
                chunk_text,
                texts,
                chunk_size=settings.app_chunk_size,
                chunk_overlap=settings.app_chunk_overlap_size,
            )
            if not chunks:
                logger.error(
                    "The document with %s is empty or consists only of spaces.",
                    document_uuid,
                )
                await _make_failed(session_factory, document_uuid)

                return

            embeddings = await embedding_client.embed_texts(chunks)
            data = [
                {
                    "chunk_index": idx,
                    "content": content,
                    "embedding": embedding,
                    "document_id": document_uuid,
                    "tenant_id": document.tenant_id,
                }
                for idx, (content, embedding) in enumerate(
                    zip(chunks, embeddings, strict=True)
                )
            ]
            async with session_factory() as session:
                await session.execute(
                    insert(Chunks).on_conflict_do_nothing(
                        constraint="uq_chunk_index_chunk_id"
                    ),
                    data,
                )
                await session.execute(
                    update(Documents)
                    .where(Documents.document_id == document_uuid)
                    .values(status=Status.READY)
                )
                await session.commit()

    except (
        StorageObjectNotFoundError,
        EmbeddingsPermanentError,
        TextExtractionError,
    ):
        logger.exception("The document %s fell due.", document_uuid)
        await _make_failed(session_factory, document_uuid)
        return
    except EmbeddingsTransientError as exc:
        job_try = ctx.get("job_try", 1)
        if not isinstance(job_try, int):
            raise RuntimeError("Job try is invalid in startup worker.") from exc
        if job_try < WorkerSettings.max_tries:
            logger.warning(
                "%s attempt, with a maximum attempts of %s for document %s. Error: %s.",
                job_try,
                WorkerSettings.max_tries,
                document_uuid,
                exc,
            )
            raise Retry(defer=job_try * 5) from exc
        else:
            logger.error(
                "The document %s has exhausted the maximum number of retries.",
                document_uuid,
            )
            await _make_failed(session_factory, document_uuid)
            return

    except Exception:
        logger.exception(
            "Unexpected error while processing document %s.", document_uuid
        )
        await _make_failed(session_factory, document_uuid)
        return


class WorkerSettings:
    functions = [process_document]
    redis_settings = redis_settings
    on_startup = startup
    on_shutdown = shutdown
    max_tries = settings.app_worker_max_tries
    retry_jobs = True
    job_timeout = settings.app_worker_processing_timeout_seconds + 60
