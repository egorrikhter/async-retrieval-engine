from typing import cast

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from fastapi import Request

PROCESS_DOCUMENT_TASK = "process_document"


def create_redis_settings(
    host: str = "localhost",
    port: int = 6379,
    database: int = 0,
    password: str | None = None,
) -> RedisSettings:
    redis_settings = RedisSettings(
        host=host, port=port, database=database, password=password
    )
    return redis_settings


async def create_arq_pool(redis_settings: RedisSettings) -> ArqRedis:
    arq_pool = await create_pool(redis_settings)
    return arq_pool


def get_arq_pool(request: Request) -> ArqRedis:
    arq_pool = cast("ArqRedis", request.app.state.arq_pool)
    return arq_pool
