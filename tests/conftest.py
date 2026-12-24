from collections.abc import AsyncGenerator, AsyncIterator, Generator
from pathlib import Path

import httpx
import pytest
from alembic.command import upgrade
from alembic.config import Config
from arq.connections import ArqRedis, RedisSettings
from pydantic import SecretStr
from sqlalchemy import URL
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.image import DockerImage
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from app.core.database import get_db_session
from app.core.embeddings import EmbeddingClient, get_embeddings
from app.core.queue import (
    create_arq_pool,
    create_redis_settings,
    get_arq_pool,
)
from app.core.storage import StorageClient, get_storage
from app.main import app

alembic_ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"

TEST_EMBEDDINGS_BASE_URL = "https://api.test-embeddings.local/v1"


@pytest.fixture
async def async_client() -> AsyncGenerator[httpx.AsyncClient, None]:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture(scope="session")
def test_container() -> Generator[URL, None, None]:
    with PostgresContainer("pgvector/pgvector:pg16") as postgres:
        url = postgres.get_connection_url()
        modified_url = make_url(url).set(drivername="postgresql+asyncpg")
        yield modified_url


@pytest.fixture(scope="session", autouse=True)
def alembic_config(test_container: URL):
    alembic_cfg = Config(file_=alembic_ini_path)
    alembic_cfg.attributes["url"] = test_container
    upgrade(config=alembic_cfg, revision="head")


@pytest.fixture(scope="session")
async def db_engine(test_container: URL) -> AsyncIterator[AsyncEngine]:
    async_engine = create_async_engine(url=test_container)
    try:
        yield async_engine
    finally:
        await async_engine.dispose()


@pytest.fixture(scope="function")
async def session_factory(
    db_engine: AsyncEngine,
) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    sessionmaker = async_sessionmaker(
        bind=db_engine, class_=AsyncSession, expire_on_commit=False
    )
    yield sessionmaker


@pytest.fixture(scope="function")
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with db_engine.connect() as conn:
        trans = await conn.begin()
        session = AsyncSession(
            bind=conn,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()


@pytest.fixture(scope="session")
def test_container_minio() -> Generator[str, None, None]:
    with DockerImage(
        path=Path(__file__).resolve().parents[1],
        dockerfile_path="Dockerfile.minio",
        tag="async-retrieval-minio:test",
        clean_up=False,
    ) as image:
        minio_container = (
            DockerContainer(str(image))
            .with_env("MINIO_ROOT_USER", "minioadmin")
            .with_env("MINIO_ROOT_PASSWORD", "minioadmin")
            .with_exposed_ports(9000)
            .with_command("server /data")
            .waiting_for(LogMessageWaitStrategy("API:"))
        )
        with minio_container as minio:
            host = minio.get_container_host_ip()
            port = minio.get_exposed_port(9000)
            endpoint_url = f"http://{host}:{port}"
            yield endpoint_url


@pytest.fixture(scope="session")
async def minio_client(test_container_minio: str) -> AsyncIterator[StorageClient]:
    async with StorageClient(
        endpoint_url=test_container_minio,
        access_key="minioadmin",
        secret_key=SecretStr("minioadmin"),
        bucket="test-bucket",
    ) as client:
        yield client


@pytest.fixture(scope="session")
def test_container_redis() -> Generator[RedisSettings, None, None]:
    with (
        DockerContainer("redis:7-alpine")
        .with_exposed_ports(6379)
        .waiting_for(LogMessageWaitStrategy("Ready to accept connections")) as redis
    ):
        host = redis.get_container_host_ip()
        port = int(redis.get_exposed_port(6379))
        yield create_redis_settings(host=host, port=port)


@pytest.fixture(scope="function")
async def arq_pool(
    test_container_redis: RedisSettings,
) -> AsyncGenerator[ArqRedis, None]:
    arq = await create_arq_pool(test_container_redis)
    try:
        yield arq
    finally:
        await arq.flushdb()
        await arq.aclose()


@pytest.fixture(scope="function")
async def embedding_client() -> AsyncIterator[EmbeddingClient]:
    async with EmbeddingClient(
        api_key=SecretStr("test_api_key"),
        base_url=TEST_EMBEDDINGS_BASE_URL,
        model="fake_model",
        dimensions=1536,
        batch_size=32,
        timeout_seconds=30.0,
        max_retries=1,
        backoff_base_seconds=0.0,
    ) as client:
        yield client


@pytest.fixture
async def api_client(
    db_session: AsyncSession,
    minio_client: StorageClient,
    arq_pool: ArqRedis,
    embedding_client: EmbeddingClient,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    await minio_client.ensure_bucket()
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[get_arq_pool] = lambda: arq_pool
    app.dependency_overrides[get_storage] = lambda: minio_client
    app.dependency_overrides[get_embeddings] = lambda: embedding_client

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
