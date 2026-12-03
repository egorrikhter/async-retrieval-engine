from io import BytesIO

import pytest
from botocore.exceptions import ClientError
from pydantic import SecretStr

from app.core.storage import StorageClient


async def test_ensure_bucket(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    response = await minio_client.s3_client.head_bucket(Bucket=minio_client.bucket)
    assert response["ResponseMetadata"]["HTTPStatusCode"] == 200
    await minio_client.ensure_bucket()


async def test_upload_doc(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    buf = BytesIO(b"some bytes")
    await minio_client.upload(
        file_obj=buf, s3_key="test-upload.txt", mime_type="text/plain"
    )
    resp = await minio_client.s3_client.get_object(
        Bucket=minio_client.bucket, Key="test-upload.txt"
    )
    assert await resp["Body"].read() == b"some bytes"
    assert resp["ContentType"] == "text/plain"


async def test_delete_doc(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    buf = BytesIO(b"some bytes")
    await minio_client.upload(
        file_obj=buf, s3_key="test-delete.txt", mime_type="text/plain"
    )
    await minio_client.delete(s3_key="test-delete.txt")
    with pytest.raises(ClientError) as exc_info:
        await minio_client.s3_client.head_object(
            Bucket="test-bucket", Key="test-delete.txt"
        )

    assert exc_info.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


async def test_out_of_async() -> None:
    client = StorageClient(
        access_key="test",
        secret_key=SecretStr("test"),
        bucket="test",
        connect_timeout=5,
        endpoint_url="test",
    )

    buf = BytesIO(b"some bytest")
    with pytest.raises(RuntimeError):
        await client.upload(s3_key="test", mime_type="test", file_obj=buf)
