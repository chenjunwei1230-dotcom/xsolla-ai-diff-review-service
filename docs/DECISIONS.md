# Architecture Decision Log

This log records significant technology, architecture, and project interpretation choices for the AI Diff Review Service.

Each entry states the decision, rationale, trade-offs, and verification method.

Status values: `approved` · `proposed` · `superseded` · `rejected`

---

## ADR-001 — Authoritative Source of Truth

**Status**: approved

**Context**:
Multiple documentation files exist (`docs/CONTRACT-CHECKLIST.md`, `docs/ARCHITECTURE.md`, `docs/TASKS.md`, `SUBMISSION.md`).

**Decision**:
`CANDIDATE-TASK.md` is the sole authoritative specification for this project. No implementation choice or project interpretation is described as an explicit contract requirement unless `CANDIDATE-TASK.md` mandates it. All implementation decisions where the contract is unspecified are explicitly labeled as project interpretations.

---

## ADR-002 — Technology Stack and Application Architecture

**Status**: approved

**Context**:
The service requires asynchronous processing, low latency, persistent storage, and contract compliance within a zero-cost single-process deployment model.

**Decision**:
- Runtime: Python 3.12
- Framework: FastAPI
- Configuration: Pydantic `BaseSettings`
- ORM: Async SQLAlchemy with `aiosqlite`
- Database: SQLite (file-backed)
- Test Framework: Pytest with `pytest-asyncio` and `httpx`
- Process Architecture: Single deployable application process running under **exactly one Uvicorn worker**.
- Package Directory: `app/` (used consistently across codebase and documentation).

---

## ADR-003 — Persistence, SQLite WAL Mode, and Database Write Serialization

**Status**: approved

**Context**:
SQLite is used for persistent storage. Up to 4 jobs process concurrently, writing findings and SSE events asynchronously.

**Decision**:
- Enable Write-Ahead Logging mode (`PRAGMA journal_mode=WAL`).
- Configure a non-zero busy timeout (`PRAGMA busy_timeout=5000`).
- **Serialize all database write transactions using an application-level `asyncio.Lock`**.
- Keep database transactions short and tightly scoped.
- Read database file path from environment configuration (`DATABASE_URL`).
- Require a persistent disk volume for SQLite file storage in production deployment.

**Trade-offs & Concurrency Reality**:
- WAL mode permits concurrent readers alongside one writer, but **WAL mode does NOT permit multiple concurrent writers**.
- Without application-level write serialization, concurrent asyncio tasks attempting writes simultaneously trigger `sqlite3.OperationalError: database is locked`. Wrapping write sessions in `asyncio.Lock` guarantees single-writer safety without blocking async read handlers.

---

## ADR-004 — Request Body Validation & Error Envelope Interpretation

**Status**: approved

**Context**:
`POST /v1/reviews` requires strict error mapping for invalid payloads. `CANDIDATE-TASK.md` specifies `invalid_json` (400), `payload_too_large` (413), and `invalid_diff` (422), but does not explicitly detail error codes for invalid `options.provider` or invalid `options.maxFindings`.

**Decision & Interpretation**:
- Malformed JSON body → HTTP `400` with `code: "invalid_json"`.
- Unsupported `provider` value (not `"mock"` or `"llm"`) → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
- `maxFindings` that is not an integer or is negative → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
- `maxFindings: 0` is allowed, returning HTTP `202 queued` and producing an empty findings list upon completion.
- Missing, empty, or unparseable `diff` string → HTTP `422` with `code: "invalid_diff"`.
- Payload size > 1 MiB (1,048,576 bytes) → HTTP `413` with `code: "payload_too_large"`.
- Unknown body fields are ignored.

---

## ADR-005 — MOCK-004 Empty Catch Block Detection

**Status**: approved

**Context**:
`CANDIDATE-TASK.md` defines MOCK-004: *"empty catch block (may span lines; report the `catch` line)"*. Rules apply to added lines only.

**Decision & Interpretation**:
- The reported `catch` line **must itself be an added line (`+`)**. A context-only `catch` line does NOT trigger the rule.
- The parser inspects subsequent added (`+`) and context (` `) lines within the same file to determine whether the catch block body is empty.
- The finding reports the **new-file line number of the added `catch` line**.
- Supports both same-line (`catch (e) {}`) and multi-line empty catch blocks.

---

## ADR-006 — Server-Sent Events (SSE) Payloads, Authentication, and Stream Replay

**Status**: approved

**Context**:
`GET /v1/reviews/{jobId}/stream` requires event streaming and finished-job stream replay.

**Decision & Interpretation**:
- **Authentication**: `GET /v1/reviews/{jobId}/stream` requires `Authorization: Bearer <token>` (HTTP `401` on failure).
- **Event Data Payloads** (*Project Interpretation*):
  - `status` event data: `{"status": "<job status>"}` (e.g. `{"status": "running"}`).
  - `finding` event data: complete `Finding` JSON object.
  - `done` event data: exact total and usage object mandated by contract `{"total": <count>, "usage": {...}}`.
- **Running Job Streaming**:
  1. Replay already persisted events in sequence order.
  2. Track last emitted sequence ID.
  3. Query new events with sequence ID > last emitted ID.
  4. Continue streaming until `done` or `failed` terminal status.
  5. Guarantee no duplicate event emission to any single connection.
- **Finished Job Streaming**: Query all events from `sse_events` table ordered by sequence ID, replay identically, and close connection.

---

## ADR-007 — Async Job Execution & Concurrency Limit (No External Broker)

**Status**: approved

**Context**:
Jobs process asynchronously with a maximum of 4 concurrent jobs.

**Decision**:
- Use `asyncio.create_task` with an `asyncio.Semaphore(4)`.
- No external message broker (Redis, Celery, ARQ).
- A 5th queued job returns `202 queued` and waits on the semaphore without failing.

---

## ADR-008 — In-Process Rate Limiting

**Status**: approved

**Context**:
30 submissions per minute on `POST /v1/reviews`.

**Decision**:
- In-process sliding-window rate limiter using `asyncio.Lock` and request timestamps.
- Excess submissions return HTTP `429` with `code: "rate_limited"` and `Retry-After` header as an integer rounded up (`math.ceil`), >= 1.
- GET endpoints (`GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`, `/health`, `/spec`) are never rate limited.

---

## ADR-009 — Strict Unified Diff Parser Validation & Raw-Text Isolation

**Status**: approved

**Context**:
Unified diff payloads submitted to `POST /v1/reviews` must be validated strictly to prevent malformed, truncated, or incomplete diffs from causing silent line-number corruption.

**Decision & Project Validation Rules**:
- **Non-Empty Hunk Body**: Every parsed hunk must contain at least one processable body line of `kind` in `("added", "removed", "context")`. A hunk header followed immediately by EOF, another header, or containing only `\ No newline at end of file` metadata raises `InvalidDiffError`.
- **Strict Hunk Line-Count Validation**: At the end of every hunk, consumed old lines (`context` + `removed`) must equal `old_count`, and consumed new lines (`context` + `added`) must equal `new_count` declared in the `@@` header. Metadata lines count toward neither total. Any count discrepancy raises `InvalidDiffError`.
- **File Raw-Text Isolation**: `ParsedFile.raw_text` for each file section contains exclusively that file's preamble lines, headers, and hunk lines, ensuring clean file-boundary chunking.

---

## ADR-010 — Provider Interface and Mock Rules Matching Engine

**Status**: approved

**Context**:
Analysis requires an abstract provider interface allowing `MockProvider` and `LLMProvider` to evaluate parsed diffs independently of job management, persistence, or HTTP routing.

**Decision**:
- **Abstract Interface**: `BaseProvider` with `analyze(diff: ParsedDiff) -> list[Finding]`.
- **Scope**: Evaluates `ParsedLine` objects where `kind == "added"`. Ignores context, removed, metadata, and header lines.
- **MOCK-003 Concatenation Matching**: Matches quoted string literals (`'...'`, `"..."`, `` `...` ``) containing SQL keywords (`SELECT`, `INSERT`, `UPDATE`, `DELETE`) that participate in `+` string concatenation on the same added line.
- **MOCK-005 Strict Equality Exclusion**: Uses regex `r"(?<![=!])==(?!=)\s*null|(?<![=!])!=(?!=)\s*null"` to match `== null` and `!= null` while strictly excluding `=== null` and `!== null`.
- **MOCK-INJ Inertness**: Matches injection phrases case-insensitively, returning findings with title `"prompt-injection content"` while leaving diff text completely inert.

---

## ADR-011 — MOCK-004 Lexical Validation and Hunk-Gap Line Continuity

**Status**: approved

**Context**:
Task 5 audit identified edge cases where property accesses / method calls (`promise.catch`, `obj?.catch`, `{ catch: ... }`, `catch() {}`) or non-contiguous diff hunk gaps could falsely trigger MOCK-004 empty catch findings.

**Decision**:
- **Property & Method Exclusion**: Property access (`.catch`, `?.catch`), identifiers, object keys (`{ catch: ... }`), and method declarations (`catch() {}`) are excluded from triggering MOCK-004.
- **Hunk-Gap Continuity Enforcement**: When `_scan_catch_block` advances across physical lines, line numbers must be strictly contiguous (`next_line.new_line_number == current_line.new_line_number + 1`).
- **Incomplete Diff Handling**: Missing diff content across non-contiguous hunk gaps makes the catch block incomplete, returning `False` without emitting a MOCK-004 finding.

---

## ADR-012 — Shared Finding Finalization Pipeline (Deduplication, Ordering, maxFindings, and Full Scan)

**Status**: approved

**Context**:
Finding objects collected from provider analysis must be deduplicated, deterministically ordered, and truncated by `maxFindings` in a unified pipeline (`app/services/finding_finalizer.py`) that guarantees identical results for polling and SSE streaming.

**Decision**:
- **Full Provider Scan Guarantee**: Provider analysis (`BaseProvider.analyze`) executes to completion over the full parsed diff payload. `maxFindings` is never passed into or evaluated within provider scan logic.
- **Exact Deduplication & Conflict Policy**: Deduplicates by exact case-sensitive string equality on `Finding.id` (`<ruleId>:<path>:<line>`). When duplicate IDs are encountered, the first complete finding object in discovery order is preserved and subsequent duplicates are discarded without field merging.
- **Deterministic Ordering**: Sorts unique findings strictly by `(f.path, f.line, f.ruleId)`:
  - `path`: lexicographic ascending (case-sensitive Unicode code point order).
  - `line`: numeric ascending (e.g. line 2 < line 10).
  - `ruleId`: lexicographic ascending (case-sensitive Unicode code point order).
- **`maxFindings` Validation & Truncation**:
  - Validates `max_findings` internally: rejects `bool` and non-integers with `TypeError`, rejects negative integers with `ValueError`.
  - `max_findings = 0` returns an empty list `[]` after completing deduplication and ordering.
  - Applies truncation `[:max_findings]` only after deduplication and ordering.

---

## ADR-013 — Deterministic File-Boundary Diff Chunking & Raw-Text Fidelity Orchestration

**Status**: approved

**Context**:
Diffs over 64 KiB (65,536 bytes) must be split into chunks of at most 64 KiB strictly on file boundaries. A single file over 64 KiB must become its own chunk. Chunking must produce findings identical to an unchunked scan.

**Decision**:
- **Raw-Text Preservation**: Semantic parsing isolates logical diff lines for path/hunk processing, while `ParsedFile.raw_text` preserves exact original submitted characters (LF, CRLF, mixed line endings, preambles, headers, hunks, body, metadata, trailing newlines).
- **Partition Property**: `"".join(file.raw_text for file in parsed_diff.files) == original_diff_text` holds for all valid parsed diffs.
- **Exact Concatenation & No Invented Separators**: File sections are combined using `"".join(f.raw_text for f in files)` without inserting synthetic separators or altering byte counts.
- **UTF-8 Byte Measurement**: Chunk sizes use exact UTF-8 encoded bytes (`len(raw_text.encode("utf-8"))`). CRLF counts as 2 bytes per line ending, LF counts as 1 byte, Unicode uses exact UTF-8 byte length.
- **Original-Order Greedy Packing**: Files are packed into chunks greedily in original order without reordering.
- **File-Boundary Integrity**: A `ParsedFile` is never split across chunks. All hunks and lines of a file remain together.
- **Oversized Single-File Isolation**: Single files with UTF-8 size > 65,536 bytes are emitted as isolated single-file chunks (`oversized_single_file = True`).
- **Global Finalization**: `analyze_diff_in_chunks` scans all chunks with the provider, combines raw findings, and applies `finalize_findings` once at the end, guaranteeing finding identity across chunking boundaries.
- **Validation Policy**: `chunk_parsed_diff` returns `[]` for empty diffs, requires `chunk_bytes` to be a positive non-boolean integer, raising `TypeError` for `bool`/non-int and `ValueError` for `<= 0`.

---

## ADR-014 — Authenticated Core Review API, Pre-Routing ASGI Authentication, and Async Job Lifecyle

**Status**: approved

**Context**:
Task 8 introduces bearer authentication for `/v1/*` routes, request payload size and JSON validation for `POST /v1/reviews`, persistent async job lifecycle management, and status polling for `GET /v1/reviews/{jobId}`.

**Decision**:
- **Pre-Routing ASGI Authentication**: Implemented as pure `AuthenticationMiddleware` wrapping the application. Intercepts any request where `path == "/v1"` or `path.startswith("/v1/")`. Evaluates `Authorization: Bearer <token>` using `secrets.compare_digest`. Unauthenticated requests immediately return HTTP 401 directly from the middleware without reaching route matching (ensuring 401 takes precedence over 404 for unknown `/v1/*` paths).
- **Public Endpoints**: `/health` and `/spec` are outside the `/v1` prefix and remain public.
- **Fail-Fast Startup**: Process fails fast during startup if `settings.api_bearer_token` is missing or empty.
- **Raw Request Body & Validation**: Handled using `request.body()`. Bodies > 1,048,576 bytes return HTTP `413 payload_too_large`. Malformed JSON returns HTTP `400 invalid_json`. Non-object root, missing/empty/unparseable diff, invalid provider, or invalid maxFindings return HTTP `422 invalid_diff`.
- **405 Method Not Allowed Policy**: Authenticated unsupported methods on existing routes return HTTP 405 with error code `"not_found"` (`{"error": {"code": "not_found", "message": "Method not allowed"}}`) to conform to published taxonomy limits.
- **Background Task Ownership**: Managed via `BackgroundTaskManager` owned by FastAPI lifespan. Tasks are stored in a strong-reference set. Lifespan shutdown awaits active tasks for a 5s grace period, cancels remaining tasks, awaits cancelled tasks with `asyncio.gather(*pending, return_exceptions=True)`, and disposes the database engine only after task cleanup completes.
- **Worker Exceptions & Cancellation**: Workers catch ordinary processing exceptions and transition job to `status="failed"` with code `"internal"`. `asyncio.CancelledError` during shutdown is re-raised without misreporting as internal failure.
- **Scheduling Failure Policy**: If background scheduling fails after queued job commit, job status is updated to `"failed"` and POST handler returns HTTP `500 internal`.
- **Two-Gate Deterministic Testing**: Supports optional test gates (`before_running_gate`, `before_analysis_gate`) to verify `queued` -> `running` -> `done` status transitions deterministically without arbitrary sleeps.

---

## ADR-015 — Task 8 Security & Validation Hardening, Strict Grammar, and Idempotent Schema Migration

**Status**: approved

**Context**:
Audit of Task 8 revealed security risks (hardcoded production bearer token default), edge-case validation gaps (`options=null` returning HTTP 202, Python stdlib `json.loads` accepting `NaN`/`Infinity` constants, double-space Authorization header bypass), non-conforming 404 error message format, and runtime table schema mismatch on legacy pre-Task-8 databases.

**Decision**:
- **No Production Default Bearer Token**: `Settings.api_bearer_token` default changed to empty string (`""`). Application startup (`main.py` lifespan) fails fast if token is missing, empty, or whitespace-only. Test environments supply `API_BEARER_TOKEN` via `os.environ` in `conftest.py`.
- **Strict Authorization Header Grammar**: Removed `.strip()` from token extraction. Enforced `auth_header.split(" ")` expecting exactly 2 parts where `parts[0].lower() == "bearer"`, `parts[1] != ""`, and `parts[1]` contains no whitespace characters. Double spaces, tabs, leading/trailing whitespace, or extra credential segments return HTTP 401 `"Missing or malformed Authorization header"`.
- **Strict `options=null` Rejection**: Explicit key-presence check (`if "options" not in data`) differentiates omitted options/empty options `{}` (uses defaults) from `options: null` or non-dict types (raises `InvalidDiffError` returning HTTP 422 `invalid_diff`).
- **Strict Non-Standard JSON Constant Rejection**: Passed `parse_constant=_reject_json_constant` callback to `json.loads` to raise `NonStandardJsonConstantError` on `NaN`, `Infinity`, or `-Infinity`. Catches non-standard JSON constants as HTTP 400 `invalid_json` ("Malformed JSON payload").
- **Exact Unmatched-Route 404 Envelope**: Standardized HTTP 404 handler in `app/errors.py` to return exact message `"Endpoint not found"` (`{"error": {"code": "not_found", "message": "Endpoint not found"}}`). Job-specific 404s (e.g. unknown job ID) maintain `"Job not found"`. HTTP 405 maintains `"Method not allowed"`.
- **Idempotent SQLite `diff_text` Migration**: Added `_migrate_sqlite_schema` helper inside `init_db()` in `app/db/session.py`. Inspects SQLite PRAGMA table_info using `ReviewJob.__tablename__` (`jobs`). If `diff_text` column is missing, executes `ALTER TABLE jobs ADD COLUMN diff_text TEXT NOT NULL DEFAULT ''`. Migration is SQLite-specific, preserves existing rows, and runs idempotently without duplicate column errors.

---

## ADR-016 — Task 9 Persistent Result Caching & Single-Flight Coordinator

**Status**: approved

**Context**:
Task 9 requires persistent caching for accepted review requests. Repeated byte-identical accepted `{diff, options}` requests must reuse prior or in-flight analysis results without re-running provider analysis, returning `"cacheHit": true` on completion.

**Decision**:
- **Deterministic SHA-256 Cache Key**: `compute_cache_key` composes a versioned length-prefixed binary structure (`v1:len:diff:provider:maxFindings`) hashed with SHA-256. Preserves exact LF/CRLF differences, Unicode code points, and trailing newlines. Resolves omitted options, empty options `{}` and explicit defaults (`provider="mock"`, `max_findings=100`) to identical cache keys.
- **Distinct Job IDs for Cache Hits**: Every repeated POST receives a new distinct `jobId` returning HTTP 202 `{"jobId": "<new-id>", "status": "queued"}`. Reusing `jobId` is deferred to Task 10 idempotency.
- **Lightweight Copy Worker**: Completed cache hits execute `run_cache_copy_job` which loads source findings and copies them as new `FindingRecord` rows for the new job, setting `input_bytes`, `chunk_count`, `status="done"`, `cache_hit=True` without calling `MockProvider.analyze`.
- **Single-Flight Coordinator**: `CacheCoordinator` on `app.state` tracks active `asyncio.Event` objects for in-flight cache keys. Follower jobs wait for source completion without holding database write locks (`db_write_lock`).
- **Safety Policies**: Failed, missing, or corrupt source jobs are invalidated under `serialized_write()` write lock and never reused.
- **Dynamic Per-Loop Write Lock**: Updated `db_write_lock` in `app/db/session.py` to use `get_db_write_lock()` per event loop with `_DbWriteLockProxy`, resolving `asyncio.Lock` event loop binding issues across pytest sessions.

---

## ADR-017 — Task 9 Audit Corrections, Legacy Schema Compatibility, Active Owner Tracking & Orphan Recovery

**Status**: approved

**Context**:
Audit of Task 9 identified two critical runtime defects:
1. Legacy SQLite databases with pre-Task-9 `cache_entries` tables enforcing `NOT NULL` constraints on `findings_json`, `input_bytes`, and `chunk_count` failed during ownership insertion with `sqlite3.IntegrityError`.
2. Server restarts while a cache owner job was in `queued` or `running` state left orphaned jobs in DB without an active worker task. Subsequent duplicate requests entered `in_flight_hit`, waited 30s for a nonexistent event, and failed.

**Decision & Implementation**:
- **Legacy Schema Compatibility & In-Flight Placeholders**: Updated `CacheEntry` model fields (`findings_json`, `input_bytes`, `chunk_count`) with `nullable=False` and non-null defaults (`"[]"`, `0`, `0`). All ownership insertions explicitly write non-null compatibility placeholders (`findings_json="[]"`, `input_bytes=0`, `chunk_count=0`). Completed results are copied from source `ReviewJob` and `FindingRecord` rows, which remain the single authoritative source of truth.
- **Active Owner Tracking in `CacheCoordinator`**: Extended `CacheCoordinator` to track active source owner tasks (`register_owner`, `unregister_owner`, `is_owner_active`). Active owner registration occurs synchronously inside `get_or_create_cache_ownership` under `serialized_write()`, eliminating any reservation gap.
- **Orphaned Owner Takeover across Process Restarts**: If a `CacheEntry` points to a `queued` or `running` source job in DB but `CacheCoordinator.is_owner_active` reports `False`, `get_or_create_cache_ownership` atomically marks the old orphaned job as `failed` (`failure_message="Job processing was interrupted"`), repoints `CacheEntry` to a new owner `ReviewJob`, registers the new owner in `CacheCoordinator`, and executes a fresh provider analysis without forcing followers to hang or fail.
- **Completed Source Integrity Validation**: Added `validate_completed_source_integrity` to verify that `done` source jobs have valid non-null `input_bytes`, `chunk_count >= 1`, and non-negative, unique `ordering_index` values on findings. Corrupt completed sources are rejected, cleared under write lock, and recomputed fresh.
- **Deterministic Terminal Cleanup**: Ensured `run_review_job` uses a `finally` block to guarantee `cache_coordinator.notify_key_done` is invoked on all terminal paths (completion, exception, cancellation, or scheduling failure). Scheduling failures remove `CacheEntry` immediately so retry requests run as fresh misses.

---

## ADR-018 — Task 10 Persistent Idempotency-Key Handling and Restart Recovery

**Status**: approved

**Context**:
Task 10 implements the persistent `Idempotency-Key` contract for `POST /v1/reviews`. Requests including an `Idempotency-Key` header must handle exact body replays by returning the original `jobId`, detect raw request body conflicts with HTTP 409 `idempotency_conflict`, survive process restarts without generating duplicate background workers, and coordinate atomically with Task 9 result caching.

**Decision & Implementation**:
- **SHA-256 Hash Storage**: The exact raw `Idempotency-Key` header string bytes are SHA-256 hashed (`compute_header_hash`) into a 64-character hex string stored in `IdempotencyRecord.idempotency_key`. The exact raw HTTP request body bytes are SHA-256 hashed (`compute_body_hash`) into a 64-character hex string stored in `IdempotencyRecord.request_hash`. The existing `IdempotencyRecord` schema (`idempotency_key String(255)`, `request_hash String(64)`, `job_id String(36)`) is preserved without table structure modifications.
- **Exact Replay & Body Conflict Behavior**:
  - Replaying the same `Idempotency-Key` header with byte-identical raw HTTP request body returns HTTP `202 queued` with the exact same `jobId` created by the initial request. Replay creates no new `ReviewJob` and does not alter `cacheHit`.
  - Replaying the same `Idempotency-Key` header with a different raw HTTP request body returns HTTP `409` with error code `"idempotency_conflict"`.
  - Validation precedence: Authentication (401), authorization, and payload size enforcement (413) occur before idempotency processing. Idempotency evaluation occurs before JSON/diff validation, returning 409 `idempotency_conflict` for conflicting bodies even if the secondary payload body is malformed JSON or an invalid diff.
- **Durable `source_job_id` Role Semantics**: Added nullable `source_job_id String(36)` to `ReviewJob`. For primary source jobs, `source_job_id` is `NULL`. For cache copy or follower jobs, `source_job_id` points to the primary source `ReviewJob`. For idempotency replay requests, `source_job_id` retains the job's original role without alteration.
- **Single-Worker Protection via `JobExecutionRegistry`**: `BackgroundTaskManager` utilizes `JobExecutionRegistry` to track active in-memory background worker executions. Process restart recovery for `queued` or `running` jobs re-submits worker execution while `JobExecutionRegistry` guarantees that exactly one active worker task executes per `jobId`.
- **Atomic Combined Idempotency & Cache Transaction**: Idempotency record creation, initial cache ownership reservation, and `ReviewJob` creation are executed inside a single `serialized_write()` database transaction block.
- **Scheduling-Failure Cleanup**: If background task submission fails, `reviews.py` cleans up the reserved job, releases in-flight coordinator locks, deletes the `IdempotencyRecord` matching `(idempotency_key == header_hash, job_id == failed_job_id)` and `CacheEntry` matching `(cache_key == cache_key, job_id == failed_job_id)` targeted specifically to the failed job, and updates the `ReviewJob` status to `failed`.
- **Restart Recovery**: Interrupted jobs in `queued` or `running` state upon server restart are recovered upon subsequent replay requests under the same `jobId` without creating duplicate jobs.
- **Scope Restriction**: Features designated for Task 11 (SSE enhancements, rate limiting adjustments, LLM integration, Docker containerization) are strictly excluded from Task 10.

---

## ADR-019 — Task 11 Server-Sent Events Persistence, Dedicated Streams Router, and Event-Driven Coordinator

**Status**: approved

**Context**:
Task 11 implements the Server-Sent Events contract (`GET /v1/reviews/{jobId}/stream`), durable event replay using SQLite `sse_events`, strict `Last-Event-ID` cursor validation, event-driven live stream notifications without polling loops, and exact status sequences (`queued` -> `running` -> `finding` -> `status: done` -> `done`).

**Decision & Implementation**:
- **Dedicated Streams Router (`app/api/streams.py`)**: Isolated SSE streaming endpoint into `streams_router` (`GET /v1/reviews/{job_id}/stream`) to maintain clean separation from `reviews.py`.
- **Atomic State and Event Persistence**: Every job status change (`queued`, `running`, `done`, `failed`) and finding insertion writes `ReviewJob` state and `SSEEvent` rows inside a single `serialized_write()` database transaction block before notifying live stream listeners.
- **Exact Event Payload Schemas & Sequence**:
  - `status`: `{"status": "queued" | "running" | "done" | "failed"}`
  - `finding`: Full `Finding` JSON object using exact public GET finding schema keys.
  - `done`: `{"total": <count>, "usage": {"inputBytes": <int>, "chunks": <int>, "cacheHit": <bool>}}`
  - Successful sequence: `status: queued` -> `status: running` -> 0..N `finding` -> `status: done` -> `done`.
  - Failed sequence: `status: queued` -> `status: running` -> `status: failed`.
- **Strict `Last-Event-ID` Cursor Grammar & Terminal Integrity**:
  - Parsed directly from raw ASGI `scope["headers"]`. Accepts only a single non-empty value containing ASCII digits `0x30-0x39` (`'0'-'9'`). Rejects duplicate headers, empty values, whitespace, `+`, `-`, letters, or 64-bit overflow as HTTP 400 `invalid_json`.
  - Validates positive cursors (`> 0`) before streaming: requires exact event ID to exist in `sse_events` and belong to `requested_job_id` (HTTP 400 `invalid_json`).
  - Terminal integrity check: Requires exactly one terminal event existing at the very end of history. Returns HTTP 500 `internal` for corrupt or contradictory history. If cursor equals terminal event ID (`last_event_id == terminal_evt.id`), returns an empty stream closing immediately.
- **Versioned Event-Driven Coordinator (`SseEventCoordinator`)**:
  - Owned by `app.state.sse_coordinator`. Tracks per-job `JobStreamChannel` with `asyncio.Condition` and generation counters (`channel.generation`).
  - Uses `SubscriptionToken` containing exact channel identity for safe unsubscription.
  - `notify_job_event` increments generation and notifies all condition waiters after transaction commit.
  - Race-free subscribe-before-query loop checks generation gap before sleeping and re-queries SQLite after wake without periodic timeout polling loops.
  - Idempotency replays do not append events or increment coordinator generation.
- **Independent Follower SSE History**: Cache-copy and follower jobs write their own `FindingRecord` rows and `SSEEvent` histories under their own unique `job_id`.

---

## ADR-020 — Task 12 Sliding-Window Rate Limiting & Integer Retry-After Header

**Status**: approved

**Context**:
Task 12 implements in-process sliding-window rate limiting for `POST /v1/reviews` enforcing the declared limit of 30 submissions per 60-second window, returning HTTP `429 rate_limited` with an integer `Retry-After` header when exceeded, while keeping all GET endpoints exempt.

**Decision & Implementation**:
- **Sliding-Window Engine (`app/core/rate_limiter.py`)**:
  - `SlidingWindowRateLimiter`: Enforces limit of 30 requests in a rolling 60.0-second window using `time.monotonic()` (or an injectable `time_func` clock for deterministic test verification) and an `asyncio.Lock`.
  - On request: purges timestamps older than `now - 60.0` seconds. If count >= 30, calculates `retry_after = max(1, math.ceil(60.0 - (now - oldest_timestamp)))` and returns `(False, retry_after)`. Otherwise records timestamp and returns `(True, None)`.
- **Pre-Parsing Rate Limit Interception**:
  - Executed at the very top of `submit_review` in `app/api/reviews.py` (after `AuthenticationMiddleware` validates Bearer token).
  - Rate limiting runs before reading request body bytes or database transactions.
  - If limit is exceeded, raises `RateLimitedError(retry_after=retry_after)` which returns HTTP 429, header `Retry-After: <integer>`, and error envelope `{"error": {"code": "rate_limited", "message": "Rate limit exceeded. Please wait before submitting another review."}}`.
- **GET Endpoint Exemption**:
  - `GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`, `/health`, and `/spec` are completely exempt from rate limiting and function normally even during POST rate limit breaches.
- **Authentication Precedence**:
  - `AuthenticationMiddleware` runs prior to route handlers. Unauthenticated POST requests return HTTP 401 `unauthorized` without consuming rate limiter slots.
- **Lifespan Lifecycle & App State Integration**:
  - `app.state.rate_limiter` is initialized during `create_app()` and `lifespan` in `app/main.py`, and reset during lifespan shutdown.

---

## ADR-023 — Task 13: Four-Job Concurrency Enforcement via JobRunner

**Status**: approved

**Context**:
Task 13 requires that at most 4 review jobs execute concurrently (`max_concurrent_jobs = 4` in `Settings`). A fifth job submitted while 4 are running must remain `queued` in the DB (not transition to `running`) until a slot frees up. The constraint must be enforced deterministically and must not rely on sleep-timing in tests.

**Decision & Implementation**:
- **New class `JobRunner` (`app/services/job_runner.py`)**:
  - Wraps a `BackgroundTaskManager` with an `asyncio.Semaphore(max_concurrent)`.
  - `submit(job_id, task_func)` creates a `guarded_task` coroutine that acquires the semaphore **inside** the asyncio Task body before calling `task_func`.
  - Because the semaphore is acquired inside the Task (not in `submit()`), the HTTP handler returns `202` immediately and the DB row is already `queued` before any slot competition occurs.
  - The semaphore is always released in the implicit `async with` finally block, even on exception or cancellation — no slot can be leaked.
- **Semaphore placement**:
  - Rejected: wrapping `BackgroundTaskManager.submit_task()` itself — would make the HTTP handler block awaiting a slot.
  - Chosen: wrapping inside `guarded_task()` — HTTP layer is non-blocking; the worker asyncio.Task competes for a slot after creation.
- **Integration**:
  - `app.state.job_runner` is initialised alongside `app.state.task_manager` in both `lifespan` and `create_app()` in `app/main.py`.
  - `conftest.py` reinitialises `app.state.job_runner` per test via the `setup_test_db` fixture for full test isolation.
  - All three submission paths in `app/api/reviews.py` (`miss`, `completed_hit`, `in_flight_hit`) route through `job_runner.submit()`.
  - `recover_and_schedule_idempotent_job` requires `job_runner: JobRunner` as a mandatory parameter without fallback to `task_manager.submit_task()`, guaranteeing that all production recovery/rescheduling branches enforce concurrency limits.
- **Existing helper `submit_job_to_manager`** in `review_jobs.py` is explicitly documented as a test-only helper for lifecycle unit tests that require fine-grained gate injection.
- **Test strategy** (`tests/test_concurrency.py`):
  - Uses `asyncio.Event` worker-entered/exited gates and `asyncio.wait_for` with bounded timeouts.
  - Asserts persisted job DB status (`queued`, `running`) and persisted SSE event history.
  - Does NOT inspect `semaphore._value` or use repeated `asyncio.sleep(0)` loops.
  - 10 deterministic test cases covering 4+1 DB-status & SSE enforcement, slot release on success/exception/cancellation, per-instance isolation, settings capacity, idempotency replay, recovery path mandatory job_runner, cache source/follower concurrency & execution limits, and fresh-app restart recovery isolation.
