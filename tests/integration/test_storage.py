from io import BytesIO

import httpx
import pytest
from botocore.exceptions import ClientError
from pydantic import SecretStr

from app.core.storage import StorageClient, StorageObjectNotFoundError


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

    status = exc_info.value.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    assert status == 404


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


async def test_download(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    buf = BytesIO(b"some bytes")
    s3_key = "test-download.txt"
    await minio_client.upload(file_obj=buf, s3_key=s3_key, mime_type="text/plain")
    resp = await minio_client.download(s3_key)
    assert resp == buf.getvalue()


async def test_invalid_download(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    with pytest.raises(StorageObjectNotFoundError):
        await minio_client.download("some_s3_key")


async def test_presigned_url(minio_client: StorageClient) -> None:
    await minio_client.ensure_bucket()
    buf = BytesIO(b"some bytes")
    s3_key = "test-url"
    await minio_client.upload(file_obj=buf, s3_key=s3_key, mime_type="text/plain")
    file_url = await minio_client.generate_presigned_url(s3_key=s3_key, expires_in=3600)

    async with httpx.AsyncClient() as client:
        response = await client.get(file_url)

    assert response.status_code == 200
    assert response.content == buf.getvalue()


async def test_expires_zero(minio_client: StorageClient) -> None:
    with pytest.raises(ValueError) as exc:
        await minio_client.generate_presigned_url(s3_key="test", expires_in=0)

    assert "A pre-signed URL cannot be less than or equal to zero" in str(exc.value)
