import logging

from app.core.config import get_settings
from app.core.queue import create_redis_settings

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


async def process_document(ctx: dict[str, object], document_id: str) -> None:
    logger.info("Document with id %s accepted for work", document_id)


class WorkerSettings:
    functions = [process_document]
    redis_settings = redis_settings
