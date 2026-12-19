import asyncio
import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.embeddings import (
    EmbeddingClient,
    EmbeddingsPermanentError,
    EmbeddingsTransientError,
)

API_KEY: SecretStr = SecretStr("fake_api_key")


def _make_client(
    base_url: str = "https://api.example.com/v1",
    api_key: SecretStr = API_KEY,
    model: str = "fake_model",
    dimensions: int = 3,
    batch_size: int = 32,
    max_retries: int = 3,
    timeout_seconds: float = 3.0,
    backoff_base_seconds: float = 0.01,
) -> EmbeddingClient:
    embedding_client = EmbeddingClient(
        base_url=base_url,
        api_key=api_key,
        model=model,
        dimensions=dimensions,
        batch_size=batch_size,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
        backoff_base_seconds=backoff_base_seconds,
    )
    return embedding_client


async def test_empty_texts(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    texts: list[str] = []
    async with _make_client() as client:
        result = await client.embed_texts(texts=texts)

    assert result == []
    assert route.call_count == 0


async def test_batching(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.11, 0.2, 0.3]},
                        {"index": 1, "embedding": [0.2, 0.3, 0.13]},
                    ]
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.7, 0.2, 0.3]},
                        {"index": 1, "embedding": [0.29, 0.3, 0.1]},
                    ]
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.23, 0.2, 0.3]},
                    ]
                },
            ),
        ]
    )

    texts: list[str] = [
        "first_text",
        "second_text",
        "third_text",
        "fourth_text",
        "fifth_text",
    ]

    async with _make_client(batch_size=2) as client:
        result = await client.embed_texts(texts)

    assert route.call_count == 3
    assert len(result) == len(texts)
    assert result == [
        [0.11, 0.2, 0.3],
        [0.2, 0.3, 0.13],
        [0.7, 0.2, 0.3],
        [0.29, 0.3, 0.1],
        [0.23, 0.2, 0.3],
    ]

    for call in range(3):
        assert (
            route.calls[call].request.headers["Authorization"]
            == f"Bearer {API_KEY.get_secret_value()}"
        )

    assert json.loads(route.calls[0].request.content) == {
        "model": "fake_model",
        "input": ["first_text", "second_text"],
    }
    assert json.loads(route.calls[1].request.content) == {
        "model": "fake_model",
        "input": ["third_text", "fourth_text"],
    }
    assert json.loads(route.calls[2].request.content) == {
        "model": "fake_model",
        "input": ["fifth_text"],
    }


async def test_sorting(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"index": 2, "embedding": [0.1, 0.2, 0.3]},
                    {"index": 0, "embedding": [0.2, 0.1, 0.4]},
                    {"index": 1, "embedding": [0.2, 0.4, 0.8]},
                ]
            },
        )
    )

    texts: list[str] = ["first_text", "second_text", "third_text"]

    async with _make_client() as client:
        result = await client.embed_texts(texts)

    assert route.call_count == 1
    assert result == [[0.2, 0.1, 0.4], [0.2, 0.4, 0.8], [0.1, 0.2, 0.3]]


async def test_out_of_async() -> None:

    texts: list[str] = ["first_text", "second_text", "third_text"]
    client = _make_client()
    with pytest.raises(RuntimeError):
        await client.embed_texts(texts)


async def test_second_success(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        side_effect=(
            httpx.Response(429, headers={"Retry-After": "5"}),
            httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.2, 0.1, 0.4]},
                    ]
                },
            ),
        )
    )
    texts: list[str] = ["test"]
    async with _make_client() as client:
        result = await client.embed_texts(texts)

    assert result == [[0.2, 0.1, 0.4]]
    assert route.call_count == 2
    assert sleeps == [5.0]


@pytest.mark.parametrize("status_code", [429, 500])
async def test_out_of_attempts(respx_mock: respx.MockRouter, status_code: int) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(status_code)
    )
    texts: list[str] = ["test"]

    async with _make_client(max_retries=2, backoff_base_seconds=0.01) as client:
        with pytest.raises(EmbeddingsTransientError):
            await client.embed_texts(texts)
    assert route.call_count == 3


async def test_network_error(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        side_effect=httpx.ConnectError(
            message="Unable to establish connection to the server"
        )
    )
    texts: list[str] = ["test"]
    async with _make_client(max_retries=2) as client:
        with pytest.raises(EmbeddingsTransientError):
            await client.embed_texts(texts)

    assert route.call_count == 3


@pytest.mark.parametrize("status_code", [400, 401])
async def test_client_error_no_retry(
    respx_mock: respx.MockRouter, status_code: int
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(status_code)
    )
    texts: list[str] = ["test"]
    async with _make_client() as client:
        with pytest.raises(EmbeddingsPermanentError):
            await client.embed_texts(texts)

    assert route.call_count == 1


@pytest.mark.parametrize(
    "return_value",
    [httpx.Response(200, content=b"not json"), httpx.Response(200, json={"wrong": 1})],
)
async def test_invalid_json_and_scheme(
    respx_mock: respx.MockRouter, return_value: httpx.Response
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=return_value
    )
    texts: list[str] = ["test"]
    async with _make_client() as client:
        with pytest.raises(EmbeddingsPermanentError) as exc:
            await client.embed_texts(texts)

    assert route.call_count == 1
    assert "Invalid response scheme." in str(exc.value)


async def test_quantity_mismatch_vectors_and_batch_size(
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.1]}]}
        )
    )
    texts: list[str] = ["first", "second"]
    async with _make_client() as client:
        with pytest.raises(EmbeddingsPermanentError):
            await client.embed_texts(texts)

    assert route.call_count == 1


async def test_quantity_mismatch_dimensions(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post("https://api.example.com/v1/embeddings").mock(
        return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1, 0.3]}]}
        )
    )
    texts: list[str] = ["test"]
    async with _make_client() as client:
        with pytest.raises(EmbeddingsPermanentError):
            await client.embed_texts(texts)

    assert route.call_count == 1
