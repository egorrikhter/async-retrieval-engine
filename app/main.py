from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.database import create_session_factory
from app.core.embeddings import EmbeddingClient
from app.core.queue import create_arq_pool, create_redis_settings
from app.core.storage import StorageClient
from app.routers.documents import router as document_router
from app.routers.healthcheck import router as healthcheck_router
from app.routers.search import router as search_router

MAX_MULTIPART_OVERHEAD_BYTES = 64 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()
    redis_settings = create_redis_settings(
        host=settings.app_redis_host,
        port=settings.app_redis_port,
        database=settings.app_redis_db,
        password=settings.app_redis_password.get_secret_value()
        if settings.app_redis_password is not None
        else None,
    )
    async with AsyncExitStack() as stack:
        async_engine, session_factory = create_session_factory(
            settings.db_url,
            settings.db_pool_size,
            settings.db_max_overflow,
            settings.db_pool_timeout,
            settings.db_pool_recycle,
            settings.db_pool_pre_ping,
        )
        app.state.session_factory = session_factory
        stack.push_async_callback(async_engine.dispose)

        storage_client = StorageClient(
            endpoint_url=settings.minio_endpoint,
            access_key=settings.app_minio_root_user,
            secret_key=settings.app_minio_root_password,
            bucket=settings.app_minio_bucket,
            connect_timeout=settings.app_minio_connect_timeout,
            read_timeout=settings.app_minio_read_timeout,
            max_pool_connections=settings.app_minio_max_pool_connections,
            region_name=settings.app_minio_region_name,
        )
        await stack.enter_async_context(storage_client)
        await storage_client.ensure_bucket()
        app.state.storage_client = storage_client

        arq_pool = await create_arq_pool(redis_settings)
        app.state.arq_pool = arq_pool
        stack.push_async_callback(arq_pool.aclose)

        embedding_client = EmbeddingClient(
            api_key=settings.app_embeddings_api_key,
            base_url=settings.app_embeddings_base_url,
            model=settings.app_embeddings_model,
            dimensions=settings.app_embeddings_dimensions,
            batch_size=settings.app_embeddings_batch_size,
            timeout_seconds=settings.app_embeddings_timeout_seconds,
            max_retries=settings.app_embeddings_max_retries,
            backoff_base_seconds=settings.app_embeddings_backoff_base_seconds,
        )
        await stack.enter_async_context(embedding_client)
        app.state.embedding_client = embedding_client

        yield


app = FastAPI(lifespan=lifespan)


class LimitSizeMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()

        content_length = Headers(scope=scope).get("content-length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return

            if length < 0:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return

            if length > settings.app_max_file_size_bytes + MAX_MULTIPART_OVERHEAD_BYTES:
                response = JSONResponse(
                    status_code=413, content={"detail": "Maximum file size exceeds."}
                )
                await response(scope, receive, send)
                return

        total = 0

        async def wrapped_receive() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                total += len(chunk)
                if (
                    total
                    > settings.app_max_file_size_bytes + MAX_MULTIPART_OVERHEAD_BYTES
                ):
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Maximum file size exceeds.",
                    )
            return message

        await self.app(scope, wrapped_receive, send)


app.add_middleware(LimitSizeMiddleware)
app.include_router(healthcheck_router)
app.include_router(document_router)
app.include_router(search_router)
