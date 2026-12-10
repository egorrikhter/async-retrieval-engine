from urllib.parse import urlparse

import pytest
from arq.connections import RedisSettings
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import URL

from app.core.config import get_settings
from app.main import lifespan


async def test_lifespan(
    test_container: URL,
    test_container_minio: str,
    test_container_redis: RedisSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_app = FastAPI()
    parsed_url = urlparse(test_container_minio)
    assert test_container.password is not None
    copy_settings = get_settings().model_copy(
        update={
            "app_postgres_user": test_container.username,
            "app_postgres_password": SecretStr(test_container.password),
            "app_postgres_db": test_container.database,
            "app_postgres_host": test_container.host,
            "app_postgres_port": test_container.port,
            "app_redis_port": test_container_redis.port,
            "app_redis_host": test_container_redis.host,
            "app_redis_db": test_container_redis.database,
            "app_redis_password": None,
            "app_minio_host": parsed_url.hostname,
            "app_minio_port": parsed_url.port,
            "app_minio_root_user": "minioadmin",
            "app_minio_root_password": SecretStr("minioadmin"),
        }
    )

    monkeypatch.setattr("app.main.get_settings", lambda: copy_settings)
    async with lifespan(test_app):
        assert hasattr(test_app.state, "session_factory")
        assert hasattr(test_app.state, "storage_client")
        assert hasattr(test_app.state, "arq_pool")

        assert await test_app.state.arq_pool.ping() is True
        await test_app.state.storage_client.s3_client.head_bucket(
            Bucket=copy_settings.app_minio_bucket
        )
    with pytest.raises(RuntimeError):
        test_app.state.storage_client.s3_client.head_bucket(
            Bucket=copy_settings.app_minio_bucket
        )
