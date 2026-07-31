# Architecture Specification — AI Diff Review Service

## Overview

This document specifies the single-process architecture for the AI Diff Review Service.
The application package is located in `app/`.

---

## Technology Stack

| Concern | Choice | Rationale |
|---|---|---|
| Runtime | Python 3.12 | Async support, typing, standard performance |
| Web framework | FastAPI | Native async, OpenAPI schema generation, SSE `StreamingResponse` |
| Data validation | Pydantic v2 | First-class FastAPI integration, strict model validation |
| Configuration | Pydantic `BaseSettings` | Centralized settings from environment variables |
| ORM | SQLAlchemy 2.x (async) | Async database access via `aiosqlite` |
| Database | SQLite (file-backed) | Zero-ops persistent storage with WAL mode and write serialization lock |
| Task Runner | In-process `asyncio` + `asyncio.Semaphore(4)` | Lightweight async job management without external message brokers |
| Test Framework | Pytest + `pytest-asyncio` + `httpx` | Async native test suite |
| Deployment | Single Python process | Exactly one Uvicorn worker process |

---

## Package Structure

```
app/
├── __init__.py
├── main.py                   # FastAPI app initialization & error handlers
├── config.py                 # Pydantic settings (BaseSettings)
├── api/
│   ├── __init__.py
│   ├── health.py             # GET /health
│   ├── spec.py               # GET /spec
│   ├── reviews.py            # POST /v1/reviews, GET /v1/reviews/{jobId}, GET /v1/reviews/{jobId}/stream
│   ├── auth.py               # Bearer token authentication dependency
│   └── errors.py             # Error envelope exception handlers
├── db/
│   ├── __init__.py
│   ├── base.py               # SQLAlchemy declarative base
│   ├── session.py            # Engine, sessionmaker, and asyncio.Lock database write lock
│   └── models.py             # Job, Finding, SSEEvent, CacheResult, IdempotencyKey models
├── services/
│   ├── __init__.py
│   ├── diff_parser.py        # Unified diff parser & line numbering engine
│   ├── finding_pipeline.py   # Merging, deduplication, sorting, truncation
│   ├── chunker.py            # File-boundary chunker (64 KiB threshold)
│   ├── cache_service.py      # Canonical SHA-256 cache lookup & storage
│   ├── idempotency_service.py # Idempotency key lookup & 409 conflict detection
│   ├── sse_service.py        # SSE event persistence & replay streamer
│   └── job_runner.py         # Async job queue & worker task
├── providers/
│   ├── __init__.py
│   ├── base.py               # Abstract Provider interface
│   ├── mock.py               # Deterministic MockProvider rules & MOCK-INJ
│   └── llm.py                # LLMProvider implementation & graceful failure
└── core/
    ├── __init__.py
    └── rate_limiter.py       # In-process sliding-window rate limiter
```

---

## Component Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      FastAPI Application                    │
│                                                             │
│  ┌────────────────┐  ┌────────────────┐  ┌────────────────┐ │
│  │ Public API     │  │  /v1 Routes    │  │  SSE Handler   │ │
│  │ /health        │  │  (Auth MW)     │  │  /stream       │ │
│  │ /spec          │  │                │  │                │ │
│  └────────────────┘  └───────┬────────┘  └───────┬────────┘ │
│                              │                   │          │
│                      ┌───────▼───────────────────▼────────┐ │
│                      │            Job Service             │ │
│                      └───────┬────────────────────────────┘ │
│                              │                              │
│          ┌───────────────────┼───────────────────┐          │
│          │                   │                   │          │
│   ┌──────▼───────┐    ┌──────▼────────┐    ┌─────▼────────┐ │
│   │ Cache Service│    │  Idempotency  │    │ Job Runner   │ │
│   └──────┬───────┘    │    Service    │    │ (asyncio     │ │
│          │            └───────────────┘    │  Semaphore)  │ │
│          │                                 └─────┬────────┘ │
│          │                                       │          │
│   ┌──────▼───────────────────────────────────────▼────────┐ │
│   │            SQLAlchemy (async via aiosqlite)           │ │
│   │            SQLite WAL Mode & busy_timeout=5000        │ │
│   │            (Serialized Writes via asyncio.Lock)       │ │
│   └───────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

---

## Database Concurrency & Persistence Design

SQLite is configured with:
- `PRAGMA journal_mode=WAL` (Write-Ahead Logging).
- `PRAGMA busy_timeout=5000` (5000 ms wait timeout).
- **Application-Level Database Write Lock**: All write operations (inserting jobs, findings, SSE events, cache entries, idempotency keys) execute within an `asyncio.Lock` critical section.

> **Concurrency Clarification**: SQLite WAL mode permits concurrent readers alongside a single writer. **WAL mode does NOT permit multiple concurrent writers**. In an async application running 4 concurrent jobs, attempting parallel writes without a lock triggers `sqlite3.OperationalError: database is locked`. The global `asyncio.Lock` in `app/db/session.py` guarantees single-writer serialization while allowing unblocked read queries.

---

## Request Processing & Validation Flow

1. **Authentication**: All `/v1/*` endpoints pass through `app/api/auth.py`. Missing or invalid `Authorization: Bearer <token>` returns HTTP `401` with `code: "unauthorized"`. `/health` and `/spec` are public.
2. **Payload Size Check**: `POST /v1/reviews` checks `Content-Length` / raw payload size against `maxPayloadBytes` (1,048,576 bytes). Over 1 MiB → HTTP `413` with `code: "payload_too_large"`.
3. **JSON & Request Validation**:
   - Malformed JSON → HTTP `400` with `code: "invalid_json"`.
   - Unsupported `provider` (not `"mock"` or `"llm"`) → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
   - `maxFindings` not an integer or negative → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
   - `maxFindings: 0` → Allowed, returns HTTP `202 queued` and produces an empty findings list.
   - Missing, empty, or unparseable `diff` string → HTTP `422` with `code: "invalid_diff"`.
   - Unknown body fields are ignored.

---

## Unified Diff Parsing & Line Tracking

`app/services/diff_parser.py` parses input diffs:
- Tracks file paths from `+++ b/<path>` headers (stripping `b/` prefix).
- Parses hunk headers `@@ -old_start,old_count +new_start,new_count @@`.
- Maintains separate new-file line counters per file and resets counters on each hunk header.
- Evaluates added (`+`) lines for findings.
- Ignores removed (`-`) lines and metadata lines such as `\ No newline at end of file`.

---

## Chunking Algorithm

Diffs over 64 KiB (65,536 bytes) are split into chunks strictly at file boundaries:
- A single file's diff never spans across two chunks.
- If a single file exceeds 64 KiB, it becomes its own isolated chunk.
- `usage.chunks` reports the total number of chunks.
- Findings from all chunks are merged, deduplicated, sorted, and truncated by `maxFindings`.

---

## MOCK-004 Empty Catch Block Detection

`MockProvider` evaluates MOCK-004:
- The reported `catch` line **must itself be an added line (`+`)**.
- The parser inspects subsequent added (`+`) and context (` `) lines within the same file to determine whether the catch block body is empty.
- Reports the new-file line number of the added `catch` line.
- Context-only catch lines do not trigger the rule.
- Supports both same-line (`catch (e) {}`) and multi-line empty catch blocks.

---

## SSE Event Storage, Streaming, and Replay

All SSE events are persisted to the `sse_events` database table with an auto-incrementing integer sequence ID (`id`).

Event Data Payloads (*Project Interpretation*):
- `status`: `{"status": "<job status>"}`
- `finding`: Complete `Finding` JSON object
- `done`: `{"total": <count>, "usage": {"inputBytes": <int>, "chunks": <int>, "cacheHit": <bool>}}`

Streaming Logic:
- **Running Jobs**: Query events where `id > last_seen_id`, stream new events as written, and end stream when `done` or `failed` event is reached.
- **Finished Jobs**: Query all events for `job_id` ordered by `id` ascending, replay identically, and close the response stream.

---

## Rate Limiting

- Enforced on `POST /v1/reviews` using an in-process sliding-window rate limiter (`app/core/rate_limiter.py`).
- Declared limit: 30 requests per minute.
- Excess submissions return HTTP `429` with `code: "rate_limited"` and `Retry-After` header as an integer rounded up (`math.ceil`), >= 1.
- GET endpoints (`GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`, `/health`, `/spec`) are never rate limited.
