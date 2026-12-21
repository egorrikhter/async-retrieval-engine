from contextlib import AsyncExitStack
from types import TracebackType
from typing import TYPE_CHECKING, BinaryIO, Self, cast

from aioboto3 import Session
from aiobotocore.config import AioConfig
from botocore.exceptions import ClientError
from fastapi import Request
from pydantic import SecretStr

if TYPE_CHECKING:
    from types_aiobotocore_s3.client import S3Client


class StorageObjectNotFoundError(Exception):
    pass


class StorageClient:
    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: SecretStr,
        bucket: str,
        connect_timeout: int = 5,
        read_timeout: int = 15,
        max_pool_connections: int = 10,
        region_name: str = "us-east-1",
    ) -> None:
        self.endpoint_url: str = endpoint_url
        self.access_key: str = access_key
        self.secret_key: SecretStr = secret_key
        self.bucket: str = bucket

        self.session: Session = Session()
        self.config: AioConfig = AioConfig(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            max_pool_connections=max_pool_connections,
            s3={"addressing_style": "path"},
        )
        self.region_name: str = region_name
        self._stack: AsyncExitStack | None = None
        self._client: S3Client | None = None

    async def __aenter__(self) -> Self:
        self._stack = AsyncExitStack()

        self._client = await self._stack.enter_async_context(
            self.session.client(
                "s3",
                endpoint_url=self.endpoint_url,
                aws_access_key_id=self.access_key,
                aws_secret_access_key=self.secret_key.get_secret_value(),
                config=self.config,
                region_name=self.region_name,
            ),
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
            self._client = None

    @property
    def s3_client(self) -> "S3Client":
        if self._client is None:
            raise RuntimeError(
                "Client not initialized. Use it through the context manager."
            )
        return self._client

    async def ensure_bucket(self) -> None:
        try:
            await self.s3_client.head_bucket(Bucket=self.bucket)
            return
        except ClientError as exc:
            error = exc.response.get("Error", {})
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = error.get("Code")
            if status != 404 and code not in {"404", "NoSuchBucket", "NotFound"}:
                raise

            try:
                await self.s3_client.create_bucket(Bucket=self.bucket)
            except ClientError as exc:
                error = exc.response.get("Error", {})
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                code = error.get("Code")
                if status != 409 and code not in {
                    "BucketAlreadyExists",
                    "BucketAlreadyOwnedByYou",
                    "409",
                }:
                    raise

    async def upload(self, s3_key: str, mime_type: str, file_obj: BinaryIO) -> None:
        await self.s3_client.upload_fileobj(
            Fileobj=file_obj,
            Bucket=self.bucket,
            Key=s3_key,
            ExtraArgs={"ContentType": mime_type},
        )

    async def delete(self, s3_key: str) -> None:
        await self.s3_client.delete_object(Bucket=self.bucket, Key=s3_key)

    async def download(self, s3_key: str) -> bytes:
        try:
            resp = await self.s3_client.get_object(Bucket=self.bucket, Key=s3_key)
        except ClientError as exc:
            error = exc.response.get("Error", {})
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = error.get("Code")
            if status == 404 or code in {"404", "NoSuchKey", "NotFound"}:
                raise StorageObjectNotFoundError(
                    f"File {s3_key} was not found in {self.bucket}."
                ) from exc
            raise
        async with resp["Body"] as stream:
            data: bytes = await stream.read()

        return data

    async def generate_presigned_url(self, s3_key: str, expires_in: int = 3600) -> str:
        if expires_in <= 0:
            raise ValueError("A pre-signed URL cannot be less than or equal to zero")

        presigned_url = await self.s3_client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self.bucket, "Key": s3_key},
            ExpiresIn=expires_in,
        )
        return presigned_url


def get_storage(request: Request) -> StorageClient:
    storage_client = cast("StorageClient", request.app.state.storage_client)
    return storage_client
