from collections.abc import AsyncIterator

import httpx


async def test_content_length_exceeds_limit(async_client: httpx.AsyncClient) -> None:
    response = await async_client.post(
        "/api/v1/documents", headers={"content-length": str(20 * 1024 * 1024)}
    )
    assert response.status_code == 413


async def test_invalid_content_length(async_client: httpx.AsyncClient) -> None:
    response = await async_client.post(
        "/api/v1/documents", headers={"content-length": "abc"}
    )
    assert response.status_code == 400


async def test_chunked_request(async_client: httpx.AsyncClient) -> None:
    async def body_stream() -> AsyncIterator[bytes]:
        yield (
            b"--someboundary\r\n"
            b'Content-Disposition: form-data; name="field"; filename="example.txt"\r\n'
            b"Content-Type: text/plain\r\n"
            b"\r\n"
        )

        for _ in range(170):
            yield b"a" * 65536

    response = await async_client.post(
        "/api/v1/documents",
        content=body_stream(),
        headers={"content-type": "multipart/form-data; boundary=someboundary"},
    )
    assert response.status_code == 413
