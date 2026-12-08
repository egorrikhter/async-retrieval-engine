import logging
from uuid import uuid4

import pytest

from app.core.config import get_settings
from app.core.queue import PROCESS_DOCUMENT_TASK
from app.worker import WorkerSettings, process_document, redis_settings


async def test_worker_func(caplog: pytest.LogCaptureFixture) -> None:
    settings = get_settings()

    assert redis_settings.host == settings.app_redis_host
    assert redis_settings.port == settings.app_redis_port
    assert redis_settings.database == settings.app_redis_db
    expected_pass = (
        settings.app_redis_password.get_secret_value()
        if settings.app_redis_password
        else None
    )
    assert redis_settings.password == expected_pass
    document_id = str(uuid4())
    with caplog.at_level(logging.INFO):
        await process_document({}, document_id)
    assert document_id in caplog.text

    assert process_document in WorkerSettings.functions
    assert process_document.__name__ == PROCESS_DOCUMENT_TASK
