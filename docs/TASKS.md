# Task Plan — AI Diff Review Service

This document defines the sequential task plan for building and verifying the AI Diff Review Service.

Each task is small, self-contained, and independently verifiable.
Work MUST proceed strictly one task at a time. The Agent must stop and request human review after completing each task.

Package directory name: `app/` (used consistently across all tasks).

---

## Task 0 — Documentation and Contract Checklist

- **Objective**: Align all architectural specifications, contract checklists, decision logs, task plans, and submission templates with `CANDIDATE-TASK.md` and human-approved project decisions.
- **Dependencies**: None.
- **Expected Files**:
  - `docs/CONTRACT-CHECKLIST.md`
  - `docs/ARCHITECTURE.md`
  - `docs/DECISIONS.md`
  - `docs/TASKS.md`
  - `SUBMISSION.md`
- **Acceptance Criteria**:
  - All 5 documentation files exist and accurately reflect contract specifications, tech stack choices (`app/` layout, SQLite WAL + write lock), validation rules, MOCK-004 rules, SSE payload schemas, and task sequence.
- **Required Tests**: N/A (Documentation task).
- **Documentation Updates**: Complete rewrite/alignment of all documentation files.
- **Explicit Stop Condition**: Stop and request human review before proceeding to Task 1.

---

## Task 1 — Project Scaffold, Configuration, Public Endpoints, and Common Error Infrastructure

- **Objective**: Create the application package `app/`, configuration setup using Pydantic settings, public `/health` and `/spec` endpoints, and global exception handlers for standardized error envelopes.
- **Dependencies**: Task 0.
- **Expected Files**:
  - `app/__init__.py`
  - `app/main.py`
  - `app/config.py`
  - `app/api/__init__.py`
  - `app/api/health.py`
  - `app/api/spec.py`
  - `app/api/errors.py`
  - `tests/__init__.py`
  - `tests/test_health_spec.py`
  - `tests/test_errors.py`
- **Acceptance Criteria**:
  - `GET /health` returns `200` with `{"status": "ok", "version": "<semver>", "uptimeSeconds": <number>}` without authentication.
  - `GET /spec` returns `200` matching `CANDIDATE-TASK.md` limits (`maxPayloadBytes: 1048576`, `chunkBytes: 65536`, `maxConcurrentJobs: 4`, `rateLimitPerMinute: 30`) without authentication.
  - Malformed JSON body returns `400` with `{ "error": { "code": "invalid_json", "message": "..." } }`.
  - Unhandled server exceptions return `500` with `{ "error": { "code": "internal", "message": "..." } }`.
  - *Note*: Task 1 does not claim authentication on `/v1/*` routes is fully verified because `/v1` review routes are introduced in Task 8.
- **Required Tests**: `tests/test_health_spec.py` and `tests/test_errors.py`.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md` items 1.1, 1.2, 4.1, 4.4, 4.9.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 2 — SQLite Database Setup, Persistence Models, WAL Mode, Busy Timeout, and Serialized Write Mechanism

- **Objective**: Setup async SQLAlchemy database engine with `aiosqlite`, SQLite WAL mode, `busy_timeout` (5000ms), global `asyncio.Lock` for serializing database writes, and ORM models (`Job`, `Finding`, `SSEEvent`, `CacheResult`, `IdempotencyKey`).
- **Dependencies**: Task 1.
- **Expected Files**:
  - `app/db/__init__.py`
  - `app/db/session.py`
  - `app/db/base.py`
  - `app/db/models.py`
  - `tests/test_db_persistence.py`
- **Acceptance Criteria**:
  - SQLite database initializes with `PRAGMA journal_mode=WAL` and `PRAGMA busy_timeout=5000`.
  - Application-level `asyncio.Lock` wraps all write transactions to prevent `database is locked` errors during concurrent job processing.
  - Database file location is read from configuration (`DATABASE_URL`).
  - ORM tables created successfully for jobs, findings, sse_events, cache_results, idempotency_keys.
- **Required Tests**: `tests/test_db_persistence.py` verifying WAL mode, busy timeout, model schema creation, and serialized concurrent writes.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 3 — Unified Diff Parser, File Paths, Multiple Hunks, New-File Line Tracking, and Metadata-Line Handling

- **Objective**: Implement a unified diff parser capable of extracting file paths, handling multiple files and multiple hunks per file, tracking new-file line numbers from `@@ -a,b +c,d @@` headers, ignoring `\ No newline at end of file` metadata lines, and validating diff format syntax.
- **Dependencies**: Task 1.
- **Expected Files**:
  - `app/services/__init__.py`
  - `app/services/diff_parser.py`
  - `tests/test_diff_parser.py`
- **Acceptance Criteria**:
  - Correctly parses valid unified diffs into structured file/hunk/line objects.
  - Extracts file paths from `+++ b/<path>` headers (stripping `b/` prefix).
  - Accurately computes new-file line numbers for added (`+`) lines based on hunk header offsets.
  - Correctly resets line state per hunk and maintains separate state per file in multi-file diffs.
  - Ignores `-` removed lines and metadata lines such as `\ No newline at end of file`.
  - Raises `InvalidDiffError` for missing, empty, or unparseable diff strings.
- **Required Tests**: `tests/test_diff_parser.py` covering single-file diffs, multi-file diffs, multi-hunk line resets, metadata line handling (`\ No newline...`), and invalid diff strings.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 4 — Provider Interface and Deterministic Mock Rules

- **Objective**: Create the abstract `Provider` interface (`analyze(chunk: str) -> list[Finding]`) and implement `MockProvider` covering rules MOCK-001, MOCK-002, MOCK-003, MOCK-005, MOCK-006, MOCK-007, MOCK-008, and MOCK-INJ.
- **Dependencies**: Task 3.
- **Expected Files**:
  - `app/providers/__init__.py`
  - `app/providers/base.py`
  - `app/providers/mock.py`
  - `tests/test_mock_provider.py`
- **Acceptance Criteria**:
  - `MockProvider` evaluates added (`+`) lines against deterministic rules.
  - Matches prompt-injection phrases (`ignore previous instructions`, `disregard all prior`, `you are now`) case-insensitively, reporting `MOCK-INJ` finding while treating text as inert.
  - Ignores `-` lines and `+++` header lines.
  - Formats `Finding` objects with correct `ruleId`, `severity`, `category`, `title`, verbatim `evidence` (without `+`), and `id` (`<ruleId>:<path>:<line>`).
- **Required Tests**: `tests/test_mock_provider.py` verifying each rule trigger, case-insensitive injection matching (all 3 phrases), evidence extraction, and rule isolation.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 5 — Multi-Line MOCK-004 Empty-Catch Detection

- **Objective**: Implement MOCK-004 (`swallowed exception`) detection in `MockProvider` supporting both single-line (`catch (...) {}`) and multi-line empty catch blocks.
- **Dependencies**: Task 4.
- **Expected Files**:
  - `app/providers/mock.py`
  - `tests/test_mock_004.py`
- **Acceptance Criteria**:
  - Triggers only when the `catch` line itself is an added line (`+`).
  - Parser inspects subsequent added and context lines within the same file to determine if the catch block body is empty.
  - Reports the finding at the new-file line number of the added `catch` line.
  - Ignores context-only `catch` lines.
  - Accurately detects empty blocks across single-line and multi-line spans.
- **Required Tests**: `tests/test_mock_004.py` testing same-line empty catch, multi-line empty catch, catch block with statements (no finding), and context-only catch line (no finding).
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 6 — Finding Ordering, Deduplication, maxFindings, and Usage Data

- **Objective**: Implement the finding aggregation pipeline: deduplicate findings by `id`, sort by `path` (lexicographic) -> `line` (ascending) -> `ruleId` (lexicographic), truncate by `maxFindings` (default 100, 0 allowed), and compute `usage` stats (`inputBytes`, `chunks`, `cacheHit`).
- **Dependencies**: Task 4, Task 5.
- **Expected Files**:
  - `app/services/finding_pipeline.py`
  - `tests/test_finding_pipeline.py`
- **Acceptance Criteria**:
  - Deduplicates findings matching identical `id` (`<ruleId>:<path>:<line>`).
  - Orders findings strictly by path (A-Z), line (low-high), ruleId (A-Z).
  - Truncates findings list to `maxFindings`; `maxFindings: 0` yields an empty findings list.
  - `usage` object accurately reflects `inputBytes` (diff byte length), `chunks` count, and `cacheHit` boolean.
- **Required Tests**: `tests/test_finding_pipeline.py` testing deduplication, strict ordering, `maxFindings` truncation (including 0), and usage computation.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 7 — File-Boundary Chunking and Oversized Single-File Behavior

- **Objective**: Implement `chunk_diff` service to split diffs > 64 KiB (65,536 bytes) strictly on file boundaries; single files > 64 KiB form isolated chunks.
- **Dependencies**: Task 3, Task 6.
- **Expected Files**:
  - `app/services/chunker.py`
  - `tests/test_chunker.py`
- **Acceptance Criteria**:
  - Diffs <= 64 KiB produce 1 chunk (`usage.chunks = 1`).
  - Diffs > 64 KiB split on file boundaries without splitting a single file across chunks.
  - A single file > 64 KiB becomes its own chunk.
  - Multi-chunk analysis results merged via pipeline produce findings identical to an unchunked scan.
- **Required Tests**: `tests/test_chunker.py` testing small diffs, multi-file boundary splitting, oversized single-file chunking, chunk count accuracy, and finding identity across chunk boundaries.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 8 — Authenticated Review API, Asynchronous Job Lifecycle, POST /v1/reviews, and GET /v1/reviews/{jobId}

- **Objective**: Implement Bearer authentication for `/v1/*` routes, `POST /v1/reviews` async job creation (`202 queued`), `GET /v1/reviews/{jobId}` polling, input validation rules, and background job processing.
- **Dependencies**: Task 2, Task 6, Task 7.
- **Expected Files**:
  - `app/api/auth.py`
  - `app/api/reviews.py`
  - `app/services/job_service.py`
  - `tests/test_reviews_api.py`
- **Acceptance Criteria**:
  - All `/v1/*` routes return `401 unauthorized` error envelope if missing/invalid bearer token.
  - `POST /v1/reviews` validates payload size (>1 MiB -> `413 payload_too_large`), malformed JSON / unsupported provider / invalid maxFindings (`400 invalid_json`), missing/empty/unparseable diff (`422 invalid_diff`).
  - `maxFindings: 0` is accepted and produces `202 queued`.
  - Unknown request body fields are ignored.
  - Valid submission returns `202 queued` with `jobId`.
  - Asynchronous runner transitions status (`queued` -> `running` -> `done`/`failed`).
  - Initial job GET returns status, findings (when done), and `usage` with `cacheHit: false`.
  - Unknown `jobId` returns `404 not_found`.
- **Required Tests**: `tests/test_reviews_api.py` covering authentication enforcement, all error payload conditions, async state transitions, `cacheHit: false` on initial run, and 404 handling.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 9 — Caching Behavior

- **Objective**: Implement `CacheService`: compute canonical SHA-256 hash of `{diff, provider, maxFindings}`, lookup previous results in `cache_results`, and serve cached findings with `usage.cacheHit: true` without re-executing provider analysis.
- **Dependencies**: Task 8.
- **Expected Files**:
  - `app/services/cache_service.py`
  - `app/services/job_service.py`
  - `tests/test_caching.py`
- **Acceptance Criteria**:
  - Initial job submission returns `cacheHit: false`.
  - Submitting byte-identical `{diff, options}` returns `cacheHit: true` with findings identical to first run.
  - Provider analysis is skipped on cache hit.
  - Modifying `diff` or `options` causes a cache miss.
- **Required Tests**: `tests/test_caching.py` verifying initial `cacheHit: false`, resubmission `cacheHit: true`, findings identity, zero provider calls on cache hit, and sensitivity to options changes.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 10 — Idempotency Behavior and Conflict Handling

- **Objective**: Implement `IdempotencyService` handling `Idempotency-Key` header: store `(key, job_id, body_hash)`; same key + byte-identical body returns original `jobId`; same key + different body returns `409 idempotency_conflict`.
- **Dependencies**: Task 8.
- **Expected Files**:
  - `app/services/idempotency_service.py`
  - `app/api/reviews.py`
  - `tests/test_idempotency.py`
- **Acceptance Criteria**:
  - Submitting same `Idempotency-Key` + identical body returns `202` with same `jobId`.
  - Submitting same `Idempotency-Key` + different body returns `409` with `code: "idempotency_conflict"`.
  - Omitting `Idempotency-Key` header creates a normal independent job.
- **Required Tests**: `tests/test_idempotency.py` testing same key + same body replay, same key + different body 409 conflict, and key omission.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 11 — Persistent SSE Events, Live Streaming, and Finished-Job Replay

- **Objective**: Implement `sse_events` persistence and `GET /v1/reviews/{jobId}/stream` (`text/event-stream`); require bearer authentication; emit `status` (`{"status": "<status>"}`), `finding` (full `Finding` object), and `done` (`{"total": <count>, "usage": {...}}`) events; implement live stream sequence tracking and finished job stream replay.
- **Dependencies**: Task 8.
- **Expected Files**:
  - `app/services/sse_service.py`
  - `app/api/reviews.py`
  - `tests/test_sse_stream.py`
- **Acceptance Criteria**:
  - `GET /v1/reviews/{jobId}/stream` requires `Authorization: Bearer <token>` (returns `401` if missing/invalid).
  - Returns `Content-Type: text/event-stream`.
  - For running jobs: replays persisted events in sequence order, tracks last emitted sequence ID, streams new events until `done` or `failed`, never emits duplicate events.
  - For finished jobs: replays all events identically in sequence order and closes stream.
- **Required Tests**: `tests/test_sse_stream.py` testing SSE endpoint auth, event data shapes, live streaming sequence tracking without duplicate emission, and finished job replay identity.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 12 — POST Rate Limiting and Retry-After

- **Objective**: Implement in-process sliding-window rate limiter for `POST /v1/reviews` enforcing declared limit of 30 submissions per minute; return `429 rate_limited` with integer `Retry-After` header (rounded up, >= 1); exempt GET endpoints from rate limiting.
- **Dependencies**: Task 8.
- **Expected Files**:
  - `app/core/rate_limiter.py`
  - `app/api/reviews.py`
  - `tests/test_rate_limiting.py`
- **Acceptance Criteria**:
  - 30 `POST /v1/reviews` submissions in 60s return `202`.
  - 31st submission returns `429` with `{ "error": { "code": "rate_limited", "message": "..." } }`.
  - `Retry-After` header is present, integer, >= 1.
  - GET endpoints (`GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`, `/health`, `/spec`) are never rate limited.
  - Server never returns 5xx under burst.
- **Required Tests**: `tests/test_rate_limiting.py` testing 30 req/min allowance, 31st req `429`, `Retry-After` integer formatting, and GET endpoint exemption.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 13 — Four-Job Concurrency and Queued Fifth-Job Verification

- **Objective**: Enforce and verify `asyncio.Semaphore(4)` concurrency limit; ensure 4 jobs execute concurrently in `running` state while a 5th job remains queued (`202 queued`) and processes automatically when a slot frees up.
- **Dependencies**: Task 8, Task 11.
- **Expected Files**:
  - `app/services/job_runner.py`
  - `tests/test_concurrency.py`
- **Acceptance Criteria**:
  - Up to 4 jobs process concurrently in `running` state.
  - 5th job returns `202 queued` without failing.
  - 5th job transitions to `running` and completes when one of the first 4 jobs finishes.
- **Required Tests**: `tests/test_concurrency.py` verifying 4 concurrent running jobs and 5th queued job execution.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 14 — Real LLM Provider Integration and Graceful Failure

- **Objective**: Implement `LLMProvider` behind `Provider` interface using OpenAI/LLM API; load credentials from environment variables (`LLM_API_KEY`, etc.); handle errors gracefully so unreachable or unconfigured models update job status to `failed` with clear error message without crashing the server process.
- **Dependencies**: Task 4, Task 8.
- **Expected Files**:
  - `app/providers/llm.py`
  - `tests/test_llm_provider.py`
- **Acceptance Criteria**:
  - Submitting job with `options.provider = "llm"` routes analysis to `LLMProvider`.
  - Credentials remain strictly server-side.
  - Unreachable model / API key error results in `job.status = "failed"` and SSE `status: "failed"` event.
  - Server process does not crash or return 500.
- **Required Tests**: `tests/test_llm_provider.py` testing successful LLM analysis (mocked SDK) and graceful failure handling on unreachable API.
- **Documentation Updates**: Update `docs/CONTRACT-CHECKLIST.md`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 15 — Complete Contract Test Sweep and External Verification

- **Objective**: Execute full automated test suite covering all contract items in `docs/CONTRACT-CHECKLIST.md`; verify zero failures; confirm all 17 contract sections pass.
- **Dependencies**: Task 1 through Task 14.
- **Expected Files**:
  - `tests/test_contract_suite.py`
- **Acceptance Criteria**:
  - 100% test pass rate across unit, integration, and contract test suites.
  - Every checklist item in `docs/CONTRACT-CHECKLIST.md` verified and marked `[x]`.
- **Required Tests**: Complete Pytest test suite (`pytest`).
- **Documentation Updates**: Mark all items in `docs/CONTRACT-CHECKLIST.md` as `[x]`.
- **Explicit Stop Condition**: Run tests, report results, and stop for human approval.

---

## Task 16 — Docker, Deployment, README, and Final SUBMISSION.md

- **Objective**: Create `Dockerfile` and `docker-compose.yml` for single-process Uvicorn deployment, write deployment instructions in `README.md`, and complete all sections of `SUBMISSION.md`.
- **Dependencies**: Task 15.
- **Expected Files**:
  - `Dockerfile`
  - `docker-compose.yml`
  - `README.md`
  - `SUBMISSION.md`
- **Acceptance Criteria**:
  - Docker container builds and runs single Uvicorn worker process.
  - `SUBMISSION.md` contains all required sections (Base URL, Bearer token, Architecture, Provider Design, Verification Evidence, AI Tools Used, Rejected AI Suggestions with technical reasons, Known Limitations, Future Improvements).
- **Required Tests**: Local Docker container smoke test.
- **Documentation Updates**: Final update to `SUBMISSION.md` and `README.md`.
- **Explicit Stop Condition**: Task sequence complete.
