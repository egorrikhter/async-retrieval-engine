import asyncio
import random
from contextlib import suppress
from types import TracebackType
from typing import Self, cast

from fastapi import Request
from httpx import AsyncClient, RequestError
from pydantic import BaseModel, SecretStr, ValidationError


class _EmbeddingItem(BaseModel):
    index: int
    embedding: list[float]


class _EmbeddingsResponse(BaseModel):
    data: list[_EmbeddingItem]


class EmbeddingsError(Exception):
    pass


class EmbeddingsTransientError(EmbeddingsError):
    pass


class EmbeddingsPermanentError(EmbeddingsError):
    pass


class EmbeddingClient:
    def __init__(
        self,
        api_key: SecretStr,
        base_url: str,
        model: str,
        dimensions: int = 1536,
        batch_size: int = 32,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
    ) -> None:
        self.api_key: SecretStr = api_key
        self.base_url: str = base_url.rstrip("/") + "/"
        self.model: str = model
        self.dimensions: int = dimensions
        self.batch_size: int = batch_size
        self.timeout_seconds: float = timeout_seconds
        self.max_retries: int = max_retries
        self.backoff_base_seconds: float = backoff_base_seconds
        self._client: AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self._client = AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.api_key.get_secret_value()}"},
            timeout=self.timeout_seconds,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> AsyncClient:
        if self._client is None:
            raise RuntimeError(
                "Client not initialized. Use it through the context manager."
            )
        return self._client

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if texts == []:
            return []

        embeddings: list[list[float]] = []

        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            embeddings.extend(await self._send_batch(batch))

        return embeddings

    async def _send_batch(self, batch: list[str]) -> list[list[float]]:
        for attempt in range(self.max_retries + 1):
            base = self.backoff_base_seconds * (2**attempt)
            jitter = random.uniform(0, base * 0.1)
            delay = base + jitter
            try:
                response = await self.client.post(
                    "embeddings", json={"model": self.model, "input": batch}
                )
            except RequestError as exc:
                if attempt == self.max_retries:
                    raise EmbeddingsTransientError(
                        "No response from the server came."
                    ) from exc

                await asyncio.sleep(delay)
                continue

            if response.status_code == 429:
                if attempt == self.max_retries:
                    raise EmbeddingsTransientError(
                        f"Embeddings API rate limited ({response.status_code}) "
                        f"after {self.max_retries + 1} attempts."
                    )
                retry_after = response.headers.get("Retry-After")
                if retry_after is not None:
                    with suppress(ValueError):
                        parsed = float(retry_after)
                        delay = max(delay, parsed)

                await asyncio.sleep(delay)
                continue

            if response.status_code >= 500:
                if attempt == self.max_retries:
                    raise EmbeddingsTransientError(
                        f"Embeddings API server error ({response.status_code}) "
                        f"after {self.max_retries + 1} attempts."
                    )

                await asyncio.sleep(delay)
                continue

            if response.status_code != 200:
                raise EmbeddingsPermanentError(
                    f"Embeddings API returned non-retryable "
                    f"status {response.status_code}."
                )

            try:
                parsed = response.json()
                validated = _EmbeddingsResponse.model_validate(parsed)
            except (ValueError, ValidationError) as exc:
                raise EmbeddingsPermanentError("Invalid response scheme.") from exc
            if len(validated.data) != len(batch):
                raise EmbeddingsPermanentError(
                    f"Was expected {len(batch)} vectors, "
                    f"obtained {len(validated.data)} vectors."
                )
            sorted_items = sorted(validated.data, key=lambda item: item.index)
            for item in sorted_items:
                if len(item.embedding) != self.dimensions:
                    raise EmbeddingsPermanentError(
                        f"Was expected {self.dimensions} dimensions, "
                        f"obtained {len(item.embedding)} dimensions."
                    )

            return [item.embedding for item in sorted_items]

        raise EmbeddingsTransientError()


def get_embeddings(request: Request) -> EmbeddingClient:
    embedding_client = cast("EmbeddingClient", request.app.state.embedding_client)
    return embedding_client
