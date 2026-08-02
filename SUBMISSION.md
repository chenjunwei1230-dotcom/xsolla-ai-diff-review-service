# Submission — AI Diff Review Service

## Service Details

- **Base URL**: https://xsolla-ai-diff-review-service-production.up.railway.app
- **Bearer token**: Provided separately in the submission email and configured server-side via `API_BEARER_TOKEN`.
- **Repository URL**: https://github.com/chenjunwei1230-dotcom/xsolla-ai-diff-review-service.git

---

## Architecture

The AI Diff Review Service is implemented as a single, lightweight, deployable Python process using FastAPI and Python 3.12, running under a single Uvicorn worker process.

```
┌───────────────────────────────────────────────────────────┐
│                    FastAPI Application                    │
│                                                           │
│  ┌───────────────┐  ┌────────────────┐  ┌───────────────┐ │
│  │ Public API    │  │  /v1 Routes    │  │ SSE Handler   │ │
│  │ /health       │  │ (Auth MW)      │  │ /stream       │ │
│  │ /spec         │  │                │  │               │ │
│  └───────────────┘  └───────┬────────┘  └───────┬───────┘ │
│                             │                   │         │
│                     ┌───────▼───────────────────▼───────┐ │
│                     │           Job Service             │ │
│                     └───────┬───────────────────────────┘ │
│                             │                             │
│         ┌───────────────────┼───────────────────┐         │
│         │                   │                   │         │
│  ┌──────▼───────┐    ┌──────▼────────┐    ┌─────▼───────┐ │
│  │ Cache Service│    │  Idempotency  │    │ Job Runner  │ │
│  └──────┬───────┘    │    Service    │    │ (asyncio    │ │
│         │            └───────────────┘    │  Semaphore) │ │
│         │                                 └─────┬───────┘ │
│         │                                       │         │
│  ┌──────▼───────────────────────────────────────▼───────┐ │
│  │           SQLAlchemy (async via aiosqlite)           │ │
│  │           SQLite with WAL mode & busy_timeout        │ │
│  │           (Serialized writes via asyncio.Lock)       │ │
│  └──────────────────────────────────────────────────────┘ │
└───────────────────────────────────────────────────────────┘
```

Implemented architectural components:
1. **Application & Routing**: FastAPI handles HTTP request routing. Public endpoints (`/health` and `/spec`) operate without authentication, while all `/v1/*` endpoints are protected by `AuthenticationMiddleware` enforcing `Authorization: Bearer <token>`.
2. **Persistence Layer**: SQLAlchemy 2.x with `aiosqlite` manages persistence in a local SQLite database (`./data/app.db`). SQLite is configured with Write-Ahead Logging (WAL) mode (`PRAGMA journal_mode=WAL`) and a busy timeout (`PRAGMA busy_timeout=5000`). Database write transactions are strictly serialized using an application-level `asyncio.Lock` (`db_write_lock` in `app/db/session.py`) to guarantee single-writer safety under concurrent task execution.
3. **Asynchronous Job Processing**: Job execution is managed in-process using `BackgroundTaskManager` and constrained by `asyncio.Semaphore(4)`. Submitted jobs immediately return `202 queued`. When a semaphore slot is available, the job transitions to `running`, executes chunked analysis, and transitions to `done` (or `failed` if an unhandled error occurs).
4. **Diff Parser & Chunking Engine**: Diffs are parsed into structured file and hunk trees (`app/services/diff_parser.py`), tracking added (`+`) lines and hunk line offsets while ignoring metadata like `\ No newline at end of file`. Diffs exceeding 64 KiB (65,536 bytes) are chunked strictly at file boundaries; single files exceeding 64 KiB become isolated chunks.
5. **Caching & Idempotency**: Caching computes a SHA-256 hash over canonical JSON `{diff, provider, maxFindings}`, returning cached findings with `usage.cacheHit: true`. Idempotency uses `Idempotency-Key` header storage `(key, job_id, body_hash)` to return identical `jobId` for duplicate bodies or HTTP `409 idempotency_conflict` for conflicting bodies.
6. **Persistent SSE Streaming & Replay**: All status transitions, findings, and completion events are stored in an `sse_events` table with auto-incrementing sequence IDs. Reconnecting to a finished job's stream replays all events in exact sequence order.

---

## Provider Design

The service decouples review analysis from HTTP delivery and job orchestration via an abstract `Provider` interface:

```python
class Provider(ABC):
    @abstractmethod
    async def analyze(self, chunk: str) -> list[Finding]:
        """Analyze a single diff chunk and return raw findings."""
        ...
```

1. **`MockProvider`**: Implements deterministic rule evaluation for rules MOCK-001 through MOCK-008 and MOCK-INJ. It evaluates added (`+`) lines, extracts exact evidence strings, calculates new-file line numbers, supports same-line and multi-line empty catch detection (MOCK-004), and matches prompt-injection phrases (`ignore previous instructions`, `disregard all prior`, `you are now`) case-insensitively while keeping injection text inert.
2. **`LLMProvider`**: Provides optional real-LLM code review capabilities behind the same provider interface. Credentials (`LLM_API_KEY`, etc.) are loaded from environment variables and remain server-side. If the LLM model is unreachable or fails, the job transitions gracefully to `status: "failed"` with a clear error message without crashing the server process.

---

## Cross-Cutting Verification

### 1. Automated Test Verification
- **Test Result**: **336 tests passed** during Task 15 verification sweep across unit, integration, and contract test suites.
- **Contract Verification Coverage**:
  - **Public Endpoints & Auth**: `/health` and `/spec` return 200 without headers; every `/v1/*` route returns 401 on missing or invalid Bearer tokens.
  - **Validation Envelopes**: Malformed JSON, unsupported provider, and invalid `maxFindings` return HTTP 400 with `invalid_json` code envelope; missing/empty/unparseable diffs return HTTP 422 with `invalid_diff` code envelope.
  - **Mock Rule Determinism**: Exact rule triggers, line numbering across multi-hunk diffs, same-line and multi-line MOCK-004 empty catch detection, and case-insensitive prompt-injection inertness verified.
  - **Chunking & Ordering**: Diffs > 64 KiB split on file boundaries, single files > 64 KiB become individual chunks, and findings are deduplicated by `id` and sorted by `(path, line, ruleId)`.
  - **Caching & Persistent Idempotency**: `Idempotency-Key` replay returns identical `jobId`; modified body with same key returns HTTP 409 `idempotency_conflict`. Re-submitting byte-identical `{diff, options}` returns HTTP 202 queued with `cacheHit: true`.
  - **SSE Stream Replay & Live Streaming**: Dedicated SSE tests in `tests/test_sse_streaming.py` verify `Content-Type: text/event-stream`, sequence tracking, finished job replay, and connection cleanup across restarts.
  - **POST Rate Limiting & Retry-After**: Verified sliding window rate limiter enforcing 30 req/min on `POST /v1/reviews`, returning HTTP 429 with integer `Retry-After` header >= 1, while GET endpoints remain exempt.
  - **Concurrency & Queuing**: Verified 4 jobs process concurrently in `running` state while a 5th job returns `202 queued` and processes automatically when a slot frees up.

### 2. Docker & Container Verification
- **Static Verification**:
  - `Dockerfile` validated with single-process Uvicorn entrypoint, non-root `appuser`, and standard-library `urllib` healthcheck on `/health`.
  - `docker-compose.yml` validated for single-service `api`, port mapping `8000:8000`, environment loading, and `./data:/app/data` volume persistence.
  - `.dockerignore` verified to exclude `.git`, `.venv`, `.env`, `data/`, `__pycache__`, and `tests/` while retaining `.env.example`.

---

## AI Tools Used

- **Primary AI Assistant**: Google Antigravity with Gemini 3.6 Flash.
- **Secondary AI Assistant**: Temporary Claude usage for initial prompt breakdown.
- **Workflow**: Contract-first engineering using explicit contract checklists (`docs/CONTRACT-CHECKLIST.md`), decision logs (`docs/DECISIONS.md`), architecture specifications (`docs/ARCHITECTURE.md`), and single-task execution loops.

---

## AI Suggestions Accepted

1. **Contract-First Task Breakdown**: Accepted the AI proposal to structure development into 16 small, independently verifiable tasks in `docs/TASKS.md` with strict human review stop points.
2. **Persistent SSE Event Storage**: Accepted storing all status transitions, findings, and completion events in a persistent `sse_events` database table to guarantee faithful stream replay across process lifecycles.
3. **Pydantic Settings Management**: Accepted using Pydantic `BaseSettings` for single-source-of-truth configuration management to guarantee `/spec` declared limits never drift from enforced limits.

---

## AI Suggestions Modified

1. **SQLite WAL Concurrency Strategy**: Modified the initial AI suggestion regarding SQLite WAL mode. The initial proposal assumed WAL mode alone allowed parallel async writes. This was modified to mandate an explicit application-level `asyncio.Lock` around database write transactions because SQLite WAL permits concurrent readers but only one writer at a time.
2. **MOCK-004 Detection Scope**: Modified the AI proposal for MOCK-004 empty catch block matching to strictly require that the `catch` line itself must be an added line (`+`), while allowing the parser to scan subsequent added and context lines within the same file for empty body `{}`.

---

## AI Suggestions Rejected and Why

1. **`atexit` Async Engine Disposal Workaround**:
   - **Technical Rationale**: Rejected using `atexit.register` to dispose an async SQLAlchemy engine. In Python `asyncio`, database connection pools must be closed asynchronously within an active event loop during application shutdown (e.g. FastAPI `lifespan` handler) rather than synchronously at interpreter shutdown.
2. **Excessive Duplicate Contract Tests**:
   - **Technical Rationale**: Rejected adding duplicate contract test suites that simply re-run existing integration tests without adding coverage. Kept the test suite clean and maintainable with exactly 336 focused tests.
3. **Hardcoded or Default Secrets**:
   - **Technical Rationale**: Rejected proposals to hardcode default bearer tokens or API keys in source code or `Dockerfile`. `API_BEARER_TOKEN` must be explicitly provided via environment variables, fast-failing on startup if missing.
4. **Redis & Celery / ARQ Infrastructure**:
   - **Technical Rationale**: Rejected external Redis task queues to avoid multi-container operational overhead. `asyncio.create_task` with `asyncio.Semaphore(4)` and an in-process sliding window rate limiter fully satisfy all concurrency and rate limiting requirements in a lightweight, single-process container.

---

## Known Limitations

1. **Single-Process Scope**: The in-process `asyncio.Semaphore(4)` and sliding window rate limiter are designed for single-instance deployment. Multi-replica horizontal scaling would require a distributed store (e.g. Redis) for state synchronization.
2. **Serialized SQLite Writes**: Database write transactions are serialized via `asyncio.Lock`. While write operations are fast, heavy concurrent write volumes queuing behind the write lock could add slight latency.

---

## What I Would Do With More Time

1. **Distributed Task Queue & State Store**: Introduce Redis/ARQ for distributed job management across horizontally autoscaled API replicas.
2. **Prometheus Metrics & Tracing**: Add Prometheus metrics endpoints (`/metrics`) and OpenTelemetry tracing for detailed job duration and queue latency monitoring.
3. **LLM Evaluation Harness**: Implement an automated evaluation benchmark suite comparing mock provider rule output against various LLM models to continuously improve code review prompt accuracy.
