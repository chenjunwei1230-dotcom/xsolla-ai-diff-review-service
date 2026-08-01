# Submission — AI Diff Review Service

## Service Details

- **Base URL**: TODO
- **Bearer token**: Provided separately in the submission email and stored only as a server environment variable.
- **Repository URL**: TODO

---

## Architecture

*(Proposed / Planned)*

The AI Diff Review Service is designed as a single, lightweight, deployable Python process using FastAPI and Python 3.12, running under a single Uvicorn worker process.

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

Key planned architectural components:
1. **Application & Routing**: FastAPI handles HTTP request routing and automatic OpenAPI schema generation. Public endpoints (`/health` and `/spec`) operate without authentication, while all `/v1/*` endpoints are protected by Bearer token authentication middleware.
2. **Persistence Layer**: SQLAlchemy 2.x with `aiosqlite` manages persistence in a local SQLite database. SQLite is configured with Write-Ahead Logging (WAL) mode (`PRAGMA journal_mode=WAL`) and a busy timeout (`PRAGMA busy_timeout=5000`). Database write transactions are strictly serialized using an application-level `asyncio.Lock` (`db_write_lock` in `app/db/session.py`) to guarantee single-writer safety under concurrent task execution. *(Implemented and verified in Task 2)*

3. **Asynchronous Job Processing**: Job execution is managed in-process using `asyncio.create_task` and constrained by an `asyncio.Semaphore(4)`. Submitted jobs immediately return `202 queued`. When a semaphore slot is available, the job transitions to `running`, invokes the provider pipeline, and transitions to `done` (or `failed` if an unhandled error occurs).
4. **Diff Parser & Chunking Engine**: Diffs are parsed into structured file and hunk trees, tracking added (`+`) lines and hunk line offsets while ignoring metadata like `\ No newline at end of file`. Diffs exceeding 64 KiB (65,536 bytes) are chunked strictly at file boundaries; single files exceeding 64 KiB become isolated chunks.
5. **Caching & Idempotency**: Caching computes a SHA-256 hash over canonical JSON `{diff, provider, maxFindings}`, returning cached findings with `usage.cacheHit: true`. Idempotency uses `Idempotency-Key` header storage `(key, job_id, body_hash)` to return identical `jobId` for duplicate bodies or HTTP `409 idempotency_conflict` for conflicting bodies.
6. **Persistent SSE Streaming & Replay**: All status transitions, findings, and completion events are stored in an `sse_events` table with auto-incrementing sequence IDs. Reconnecting to a finished job's stream replays all events in exact sequence order.

---

## Provider Design

*(Proposed / Planned)*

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

- **Status**: Verified Tasks 1–11 (276 automated unit/integration tests passing).

The following cross-cutting verification test suite has been executed:

- **Public Endpoints & Auth** *(Task 8 Verified)*: Verified `/health` and `/spec` return 200 without headers, while every `/v1/*` route returns 401 on missing or invalid Bearer tokens.
- **Validation Envelopes** *(Task 8 Verified)*: Verified malformed JSON, unsupported provider, and invalid `maxFindings` return HTTP 400 with `invalid_json` code envelope; missing/empty/unparseable diffs return HTTP 422 with `invalid_diff` code envelope.
- **Mock Rule Determinism** *(Task 4 Verified)*: Verified exact rule triggers, line numbering across multi-hunk diffs, same-line and multi-line MOCK-004 empty catch detection, and case-insensitive prompt-injection inertness.
- **Chunking & Ordering** *(Task 7 Verified)*: Verified diffs > 64 KiB split on file boundaries, single files > 64 KiB become individual chunks, and findings are deduplicated by `id` and sorted by `(path, line, ruleId)`.
- **Caching & Persistent Idempotency** *(Task 9 & Task 10 Verified)*:
  - Task 10 persistent idempotency implemented: exact raw request body replay with `Idempotency-Key` returns the exact same `jobId` without creating new jobs; changed raw request body with same key returns HTTP 409 `idempotency_conflict`.
  - Task 9 persistent result caching remains passing: resubmitting byte-identical `{diff, options}` returns HTTP 202 queued with a distinct new `jobId` and completes with `cacheHit: true`.
  - Process restart recovery preserves the idempotent `jobId` across restarts for `queued` and `running` jobs.
- **SSE Stream Replay & Live Streaming** *(Task 11 Verified)*:
  - 20 dedicated SSE automated tests passing in `tests/test_sse_streaming.py`.
  - Verified `GET /v1/reviews/{jobId}/stream` requires Bearer auth, returns `text/event-stream`, streams events in exact sequence order (`status: queued`, `status: running`, `finding`, `status: done`, `done`), validates `Last-Event-ID` from raw scope headers with exact equality cursor matching, replays finished jobs identically, and handles true unbuffered ASGI incremental delivery, two-client simultaneous notifications, genuine ASGI disconnects, token identity cleanup, and App A -> App B -> App C lifespan restart recovery.
- **POST Rate Limiting & Retry-After** *(Task 12 Verified)*:
  - 6 dedicated rate limiting automated tests passing in `tests/test_rate_limiting.py` (289 total suite tests passing).
  - Verified in-process sliding-window rate limiter enforcing 30 requests per minute on `POST /v1/reviews`.
  - Verified 31st request returns HTTP 429 `rate_limited` with an integer `Retry-After` header >= 1.
  - Verified all GET endpoints (`GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`, `/health`, `/spec`) remain exempt from rate limiting during POST limit breaches.
  - Verified unauthenticated requests return HTTP 401 without consuming rate limit slots.

---

## AI Tools Used

- **AI Assistant**: Antigravity AI Coding Assistant (Google DeepMind).
- **Workflow**: Contract-first engineering using explicit contract checklists (`docs/CONTRACT-CHECKLIST.md`), decision logs (`docs/DECISIONS.md`), architecture specifications (`docs/ARCHITECTURE.md`), and single-task execution loops.

---

## AI Suggestions Accepted

1. **Contract-First Task Breakdown**: Accepted the AI proposal to structure development into 17 small, independently verifiable tasks in `docs/TASKS.md` with strict human review stop points.
2. **Persistent SSE Event Storage**: Accepted storing all status transitions, findings, and completion events in a persistent `sse_events` database table to guarantee faithful stream replay across process lifecycles.
3. **Pydantic Settings Management**: Accepted using Pydantic `BaseSettings` for single-source-of-truth configuration management to guarantee `/spec` declared limits never drift from enforced limits.

---

## AI Suggestions Modified

1. **SQLite WAL Concurrency Strategy**: Modified the initial AI suggestion regarding SQLite WAL mode. The initial proposal assumed WAL mode alone allowed parallel async writes. This was modified to mandate an explicit application-level `asyncio.Lock` around database write transactions because SQLite WAL permits concurrent readers but only one writer at a time.
2. **MOCK-004 Detection Scope**: Modified the AI proposal for MOCK-004 empty catch block matching to strictly require that the `catch` line itself must be an added line (`+`), while allowing the parser to scan subsequent added and context lines within the same file for empty body `{}`.

---

## AI Suggestions Rejected and Why

1. **Rejected Suggestion**: Use Redis and Celery/ARQ for background task queueing and rate limiting.
   - **Technical Rationale**: Introduces external infrastructure dependencies (Redis daemon) that violate the zero-ops, single-process deployment requirement. `asyncio.create_task` with an `asyncio.Semaphore(4)` and an in-process sliding window rate limiter fully satisfy all concurrency (4 jobs) and rate limiting (30 req/min) requirements within a single deployable Uvicorn process.
2. **Rejected Suggestion**: Store SSE stream events in memory (Python `dict`/`list`) for streaming delivery.
   - **Technical Rationale**: In-memory event buffers do not survive process restarts and cannot guarantee 100% faithful event replay for finished jobs if the service is restarted. Storing events in the `sse_events` database table ensures durable, deterministic stream replay across process lifecycles.
3. **Rejected Suggestion**: Return HTTP 500 error when the LLM provider fails or is unreachable.
   - **Technical Rationale**: Violates the contract requirement that LLM provider failures must degrade gracefully to a `failed` job state with a clear error message, rather than returning HTTP 500 or crashing the service process.

---

## Known Limitations

1. **Horizontal Scaling**: The in-process `asyncio.Semaphore` and sliding window rate limiter are designed for single-instance deployment. For multi-replica horizontal scaling, a distributed store (e.g. Redis) for state and rate limits would be required.
2. **Single SQLite Writer**: Database write transactions are serialized via `asyncio.Lock`. While write transactions are short, high-throughput concurrent writes could introduce queuing latency behind the write lock.

---

## What I Would Do With More Time

1. **Distributed Task Queue & Locks**: Introduce Redis/ARQ for distributed task queueing and rate limiting across multi-replica deployments.
2. **Observability & Metrics**: Add Prometheus metrics endpoints and OpenTelemetry distributed tracing for fine-grained job lifecycle monitoring.
3. **Advanced LLM Prompt Engineering & Benchmarking**: Expand prompt evaluation and benchmark test suites across multiple LLM vendors for enhanced code review finding quality.
