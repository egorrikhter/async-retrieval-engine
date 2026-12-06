from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from app.core.config import get_settings
from app.core.database import create_session_factory
from app.core.queue import create_arq_pool, create_redis_settings
from app.core.storage import StorageClient
from app.routers.documents import router as document_router
from app.routers.healthcheck import router as healthcheck_router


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
        yield


app = FastAPI(lifespan=lifespan)

app.include_router(healthcheck_router)
app.include_router(document_router)
