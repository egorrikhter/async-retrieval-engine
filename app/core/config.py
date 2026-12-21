from enum import StrEnum
from functools import lru_cache
from typing import Annotated, ClassVar, Self

from pydantic import (
    BeforeValidator,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

type CleanStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


def _empty_str_to_none(v: object) -> object:
    return None if v == "" else v


type OptionalSecretStr = Annotated[
    SecretStr | None, BeforeValidator(_empty_str_to_none)
]


def to_upper(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


def to_lower(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


class AppEnv(StrEnum):
    LOCAL = "local"
    PROD = "prod"
    TEST = "test"


class LogLevel(StrEnum):
    INFO = "INFO"
    DEBUG = "DEBUG"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class Settings(BaseSettings):
    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_file=".env", extra="ignore", frozen=True
    )

    app_postgres_user: CleanStr
    app_postgres_password: Annotated[SecretStr, Field(min_length=1)]
    app_postgres_db: CleanStr
    app_postgres_host: CleanStr = "localhost"

    app_postgres_port: Annotated[int, Field(ge=1, le=65535)] = 5432

    app_log_level: Annotated[
        LogLevel,
        BeforeValidator(to_upper),
    ] = LogLevel.INFO
    app_env: Annotated[AppEnv, BeforeValidator(to_lower)] = AppEnv.LOCAL
    app_debug: bool = False

    app_redis_port: Annotated[int, Field(ge=1, le=65535)] = 6379
    app_redis_db: Annotated[int, Field(ge=0)] = 0
    app_redis_host: CleanStr = "localhost"
    app_redis_password: OptionalSecretStr = None

    app_minio_root_user: CleanStr
    app_minio_root_password: Annotated[SecretStr, Field(min_length=1)]
    app_minio_host: CleanStr = "localhost"
    app_minio_port: Annotated[int, Field(ge=1, le=65535)] = 9000
    app_minio_bucket: CleanStr = "documents"

    db_pool_size: Annotated[int, Field(ge=5, le=10)] = 5
    db_max_overflow: Annotated[int, Field(ge=10, le=20)] = 10
    db_pool_timeout: Annotated[int, Field(ge=30, le=60)] = 30
    db_pool_recycle: Annotated[int, Field(ge=1800, le=3600)] = 1800
    db_pool_pre_ping: bool = True

    app_minio_ssl: bool = False

    app_minio_connect_timeout: Annotated[int, Field(ge=1, le=30)] = 5
    app_minio_read_timeout: Annotated[int, Field(ge=10, le=60)] = 15
    app_minio_max_pool_connections: Annotated[int, Field(ge=1, le=30)] = 10
    app_minio_region_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ] = "us-east-1"
    app_minio_presigned_url_expires_seconds: Annotated[int, Field(gt=0)] = 3600

    app_max_file_size_bytes: Annotated[int, Field(gt=0)] = 10 * 1024 * 1024

    app_chunk_size: Annotated[int, Field(gt=0)] = 1000
    app_chunk_overlap_size: Annotated[int, Field(ge=0)] = 200

    app_embeddings_api_key: Annotated[SecretStr, Field(min_length=1)]
    app_embeddings_base_url: CleanStr = "https://api.openai.com/v1"
    app_embeddings_model: CleanStr = "text-embedding-3-small"
    app_embeddings_dimensions: Annotated[int, Field(gt=0)] = 1536
    app_embeddings_batch_size: Annotated[int, Field(ge=1, le=2048)] = 32
    app_embeddings_timeout_seconds: Annotated[float, Field(gt=0)] = 30.0
    app_embeddings_max_retries: Annotated[int, Field(ge=0)] = 3
    app_embeddings_backoff_base_seconds: Annotated[float, Field(gt=0)] = 1.0

    app_worker_processing_timeout_seconds: Annotated[int, Field(gt=0)] = 840
    app_worker_max_tries: Annotated[int, Field(gt=0)] = 3
    app_worker_defer: Annotated[int, Field(gt=0)] = 5

    @model_validator(mode="after")
    def validate_overlap_size(self) -> Self:
        if self.app_chunk_overlap_size >= self.app_chunk_size:
            raise ValueError("Chunk overlap must be lower than chunk size.")
        return self

    @model_validator(mode="after")
    def validate_prod_constraints(self) -> Self:
        if self.app_env == AppEnv.PROD and self.app_debug:
            raise ValueError("DEBUG must be False in production.")
        if (
            self.app_env == AppEnv.PROD
            and len(self.app_postgres_password.get_secret_value()) < 12
        ):
            raise ValueError("Postgresql password must be at least 12 characters.")
        return self

    @property
    def db_url(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.app_postgres_user,
            password=self.app_postgres_password.get_secret_value(),
            host=self.app_postgres_host,
            port=self.app_postgres_port,
            database=self.app_postgres_db,
        )

    @property
    def minio_endpoint(self) -> str:
        if self.app_minio_ssl is False:
            return f"http://{self.app_minio_host}:{self.app_minio_port}"
        return f"https://{self.app_minio_host}:{self.app_minio_port}"


@lru_cache
def get_settings() -> Settings:
    return Settings.model_validate({})
