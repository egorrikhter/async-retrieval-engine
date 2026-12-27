# async-retrieval-engine

Asynchronous multi-tenant document ingestion and vector retrieval API built with **FastAPI**, **PostgreSQL (`pgvector`)**, **SQLAlchemy 2.0 (`asyncpg`)**, **Redis + Arq**, and **MinIO (S3)**.

Documents (`PDF`, `TXT`, `Markdown`) are uploaded asynchronously to object storage, queued for background parsing, chunking, and embedding generation, and queried via tenant-isolated B-Tree pre-filtered vector search with short-lived S3 presigned download URLs.

---

## Architecture

```mermaid
flowchart LR
    Client["Client / RAG Agent"]

    subgraph API["FastAPI Service (async)"]
        Upload["POST /api/v1/documents"]
        Status["GET /api/v1/documents/{id}"]
        Search["POST /api/v1/search"]
    end

    subgraph Infra["Stateful Infrastructure"]
        MinIO["MinIO (S3 Object Storage)"]
        PG["PostgreSQL 16 + pgvector<br/>(HALFVEC(1536), B-Tree + HNSW)"]
        Redis["Redis 7 (Arq Queue)"]
    end

    subgraph Background["Arq Worker"]
        Worker["process_document<br/>(Extract → Chunk → Embed → Bulk Insert)"]
    end

    LLM["OpenAI-Compatible<br/>Embeddings API"]

    Client -->|"multipart upload"| Upload
    Upload -->|"1. stream upload"| MinIO
    Upload -->|"2. INSERT PENDING"| PG
    Upload -->|"3. enqueue (_job_id)"| Redis

    Redis -->|"pop job"| Worker
    Worker -->|"atomic claim (UPDATE RETURNING)"| PG
    Worker -->|"download bytes"| MinIO
    Worker -->|"batched embed (retries + backoff)"| LLM
    Worker -->|"executemany ON CONFLICT DO NOTHING + READY"| PG

    Client -->|"poll status (X-Tenant-ID)"| Status
    Status -->|"SELECT"| PG

    Client -->|"query + filters (X-Tenant-ID)"| Search
    Search -->|"embed query"| LLM
    Search -->|"MATERIALIZED CTE B-Tree pre-filter<br/>+ cosine_distance"| PG
    Search -->|"presigned URL (local HMAC)"| MinIO
```

---

## Key Engineering Decisions

- **B-Tree Pre-Filtering Before Vector Ranking (`MATERIALIZED` CTE):** In multi-tenant `pgvector` tables, letting PostgreSQL run HNSW post-filtering (`ef_search = 40` globally, then filter by `tenant_id`) can return `0` rows for a small tenant even when it has thousands of matching chunks. `POST /api/v1/search` isolates tenant/document/status filtering inside a `WITH filtered AS MATERIALIZED (...)` CTE using `Chunks.is_deleted == false()` (matching PostgreSQL's `WHERE is_deleted = false` partial index AST, unlike `IS false`), guaranteeing `Index Scan` on `idx_tenant_id` / `idx_documents_id` before computing `cosine_distance`. Verified by an `EXPLAIN` integration test.
- **`HALFVEC(1536)` Storage:** Uses 16-bit half-precision vectors (`pgvector` `HALFVEC`) instead of 32-bit `VECTOR`, halving storage and index memory footprint (~3 KB vs ~6 KB per 1536-d vector — fitting 2 tuples per 8 KB PostgreSQL page instead of 1) with negligible recall loss.
- **Compensating Ingestion Saga & ASGI Size Guard:** `POST /api/v1/documents` enforces upload size limits at the raw ASGI middleware layer (both `Content-Length` and streaming chunk count) before buffering, validates actual file MIME types via `libmagic` magic bytes, and runs compensating rollbacks (deleting S3 objects / DB rows) if downstream DB commit or Redis enqueue fails.
- **Idempotent, Crash-Safe Arq Worker:**
  - Deduplicates enqueued jobs via `_job_id = str(document_id)` and claims documents atomically with `UPDATE ... RETURNING` (`PENDING` on `job_try == 1`, `IN_WORK` on retries).
  - Separates internal processing timeout (`asyncio.timeout`) from Arq's `job_timeout` (+60s margin) so timed-out jobs raise `TimeoutError` (`Exception`, not `CancelledError`), cleanly marking the document `FAILED` instead of stranding it in `IN_WORK`.
  - Uses SQLAlchemy `executemany` (`insertmanyvalues`) with `ON CONFLICT DO NOTHING` to stay under `asyncpg`'s 32,767 bind-parameter limit on large 10 MiB documents while keeping retries idempotent.
  - Offloads synchronous `pypdf` extraction and `libmagic` inspection to worker threads via `asyncio.to_thread` without blocking the event loop.
- **Tenant Isolation & Presigned Downloads:** All document reads/searches enforce mandatory `X-Tenant-ID` scoping and composite `(document_id, tenant_id)` foreign keys. Missing, soft-deleted, and foreign-tenant documents uniformly return `404 Not Found` (preventing resource enumeration). Search results return locally signed MinIO presigned URLs (cached per `source_path` within a request) instead of proxying binary files through FastAPI or exposing a public bucket.
- **Deterministic Resource Lifecycle:** Both FastAPI `lifespan` and Arq worker `startup`/`shutdown` manage DB pools, S3 clients, Redis pools, and `httpx` embedding clients through `contextlib.AsyncExitStack`, preventing leaked connections on partial startup failure.

---

## Tech Stack

| Layer | Technology |
|---|---|
| API Framework | FastAPI, Pydantic v2, Uvicorn |
| Database & Vector Search | PostgreSQL 16, `pgvector` (`HALFVEC`), SQLAlchemy 2.0 (`asyncpg`), Alembic |
| Background Queue & Worker | Redis 7, Arq |
| Object Storage | MinIO (S3-compatible), `aioboto3` |
| HTTP & Document Parsing | `httpx`, `pypdf`, `python-magic` |
| Quality & Testing | `pytest`, `pytest-asyncio`, `testcontainers`, `respx`, `mypy --strict`, `ruff` |

---

## Quick Start

### Prerequisites
- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)
- Docker & Docker Compose
- `libmagic` installed locally (macOS: `brew install libmagic`; Ubuntu/Debian: `apt-get install libmagic1`)

### 1. Configure environment & install dependencies

```bash
cp .env.example .env
# Set APP_EMBEDDINGS_API_KEY (and optional provider URL/model) in .env
uv sync --all-groups
```

### 2. Start infrastructure & background worker

```bash
docker compose up -d --build
```

This starts PostgreSQL (`pgvector/pgvector:pg16`), MinIO (`:9000` API, `:9001` console), Redis (`:6379`), and the Arq worker container.

### 3. Apply database migrations & run the API

```bash
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/healthcheck` | Liveness check (`{"status": "OK"}`) |
| `POST` | `/api/v1/documents` | Upload a document (`PDF`, `TXT`, `MD`), persist metadata, enqueue background processing (`202 Accepted`) |
| `GET` | `/api/v1/documents/{document_id}` | Poll ingestion status (`pending`, `in_work`, `ready`, `failed`) scoped to `X-Tenant-ID` |
| `POST` | `/api/v1/search` | Tenant-scoped pre-filtered vector search returning ranked chunks, document metadata, and presigned download URLs |

### Example Workflow (`curl`)

```bash
TENANT_ID="11111111-1111-1111-1111-111111111111"

# 1. Healthcheck
curl http://localhost:8000/healthcheck

# 2. Upload a document (returns 202 with document_id)
curl -X POST http://localhost:8000/api/v1/documents \
  -F "tenant_id=${TENANT_ID}" \
  -F "file=@sample.pdf"

# 3. Poll ingestion status
curl http://localhost:8000/api/v1/documents/<DOCUMENT_ID> \
  -H "X-Tenant-ID: ${TENANT_ID}"

# 4. Run vector search with optional filters
curl -X POST http://localhost:8000/api/v1/search \
  -H "Content-Type: application/json" \
  -H "X-Tenant-ID: ${TENANT_ID}" \
  -d '{
    "query": "How does background retry handling work?",
    "top_k": 5,
    "file_type": "application/pdf"
  }'
```

---

## Testing & Code Quality

Integration tests run against **real** PostgreSQL (`pgvector`), Redis, and MinIO containers via `testcontainers-python` (only external Embeddings HTTP calls are mocked with `respx`):

```bash
# Lint & format check
uv run ruff check .
uv run ruff format --check .

# Strict static type checking (app, tests, alembic)
uv run mypy

# Full test suite with branch coverage (105 tests, ~92% coverage)
uv run pytest --cov=app --cov-branch --cov-fail-under=85 tests/
```
