# AI Diff Review Service

An asynchronous, single-pass AI code review HTTP service built with Python 3.12 and FastAPI. Clients POST unified diffs to receive structured code review findings delivered via polling or persistent Server-Sent Events (SSE).

---

## 1. Project Overview

The AI Diff Review Service processes unified diffs asynchronously through a provider interface supporting deterministic rule-based reviews (`mock`) and LLM-driven reviews (`llm`).

The service enforces strict contract guarantees:
- **Asynchronous Execution**: Immediate HTTP `202 Accepted` response with a unique `jobId`.
- **Deterministic Mock Review**: Exact rule matching on added (`+`) lines without external model dependencies.
- **Deduplication & Strict Ordering**: Findings deduplicated by ID (`<ruleId>:<path>:<line>`) and sorted by `path` (lexicographic) -> `line` (ascending) -> `ruleId` (lexicographic).
- **File-Boundary Chunking**: Diffs exceeding 64 KiB (65,536 bytes) split strictly on file boundaries.
- **Result Caching**: Identical `{diff, options}` payloads return `cacheHit: true` without re-executing analysis.
- **Persistent Idempotency**: Headers with `Idempotency-Key` return identical `jobId` for identical payloads, or HTTP `409` conflict for mismatched payloads.
- **Durable Stream Replay**: Status transitions, findings, and completion events persist in SQLite for exact SSE replay.

---

## 2. Implemented Features

- Public `/health` and `/spec` endpoints matching declared limits.
- Bearer token authentication middleware protecting all `/v1/*` routes.
- In-process sliding window rate limiting (30 `POST /v1/reviews` submissions per minute).
- `asyncio.Semaphore(4)` concurrency manager supporting up to 4 concurrent running jobs while queueing additional submissions.
- Multi-line `MOCK-004` empty-catch detection and `MOCK-INJ` prompt-injection finding generation with inert text treatment.
- Full SQLite persistence with Write-Ahead Logging (WAL) mode and serialized write transactions via `asyncio.Lock`.
- Graceful degradation for the `llm` provider choice when unconfigured or unreachable.

---

## 3. Architecture Summary

The service runs as a single deployable Uvicorn worker process.

```
┌─────────────────────────────────────────────────────────────┐
│                     FastAPI Application                     │
│                                                             │
│  ┌───────────────┐   ┌─────────────────┐  ┌───────────────┐ │
│  │ Public API    │   │ /v1 Routes      │  │ SSE Handler   │ │
│  │ /health       │   │ (Auth Middleware)│ │ /stream       │ │
│  │ /spec         │   │                 │  │               │ │
│  └───────────────┘   └────────┬────────┘  └───────┬───────┘ │
│                               │                   │         │
│                      ┌────────▼───────────────────▼───────┐ │
│                      │            Job Service             │ │
│                      └────────┬───────────────────────────┘ │
│                               │                             │
│          ┌────────────────────┼────────────────────┐        │
│          │                    │                    │        │
│   ┌──────▼───────┐    ┌───────▼────────┐    ┌──────▼──────┐ │
│   │ Cache Service│    │  Idempotency   │    │ Job Runner  │ │
│   └──────┬───────┘    │    Service     │    │ (asyncio    │ │
│          │            └────────────────┘    │  Semaphore) │ │
│          │                                  └──────┬──────┘ │
│          │                                         │        │
│   ┌──────▼─────────────────────────────────────────▼──────┐ │
│   │            SQLAlchemy (async via aiosqlite)          │ │
│   │            SQLite WAL Mode & busy_timeout=5000        │ │
│   │            (Serialized Writes via asyncio.Lock)       │ │
│   └───────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

---

## 4. Prerequisites

- **Python**: 3.12 or higher (for local execution)
- **Docker & Docker Compose**: Modern Docker Compose V2 (for containerized execution)

---

## 5. Environment Configuration

Copy `.env.example` to `.env` before running the service:

```bash
cp .env.example .env
```

### Environment Variables (`app/config.py`)

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `API_BEARER_TOKEN` | **Yes** | *(None)* | Mandatory secret bearer token for `/v1/*` route authentication. |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./data/app.db` | SQLAlchemy database connection string. |
| `SQLITE_BUSY_TIMEOUT` | No | `5000` | SQLite busy timeout in milliseconds. |
| `MAX_PAYLOAD_BYTES` | No | `1048576` | Maximum diff submission size in bytes (1 MiB). |
| `CHUNK_BYTES` | No | `65536` | Chunk split threshold in bytes (64 KiB). |
| `MAX_CONCURRENT_JOBS` | No | `4` | Maximum concurrent active processing jobs. |
| `RATE_LIMIT_PER_MINUTE` | No | `30` | Rate limit window cap for `POST /v1/reviews`. |
| `LLM_API_KEY` | No | `""` | Server-side API key for optional `llm` provider. |
| `LLM_MODEL` | No | `""` | Model identifier (e.g. `gpt-4o-mini`). |
| `LLM_BASE_URL` | No | `https://api.openai.com/v1` | Base URL for LLM provider API requests. |
| `LLM_TIMEOUT_SECONDS` | No | `30.0` | HTTP client timeout for LLM provider calls. |

> **Note**: `API_BEARER_TOKEN` is **mandatory**. Application startup will fail fast if `API_BEARER_TOKEN` is missing or empty.

---

## 6. Local Installation and Startup

1. Create and activate a Python virtual environment:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # Linux/macOS:
   source .venv/bin/activate
   ```

2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

3. Set `API_BEARER_TOKEN` in `.env` (or environment):
   ```bash
   API_BEARER_TOKEN=my-secret-token
   ```

4. Start the service with Uvicorn:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

---

## 7. Docker Compose Startup

Ensure `.env` exists and contains `API_BEARER_TOKEN`.

```bash
# Validate Docker Compose configuration
docker compose config

# Build and start the container in detached mode
docker compose up --build -d

# Verify container status
docker compose ps

# View container logs
docker compose logs api

# Stop and remove container
docker compose down
```

---

## 8. Mock Provider Usage

The `mock` provider is fully deterministic and requires **no external LLM API key**.

Submit `options.provider = "mock"` (or omit `options.provider` to use the default `"mock"` option).

The mock provider evaluates added (`+`) lines against rules MOCK-001 through MOCK-008 and MOCK-INJ:
- MOCK-001: `eval(` usage
- MOCK-002: Hardcoded credentials matching regex
- MOCK-003: SQL keywords inside string concatenation with `+`
- MOCK-004: Empty catch blocks (single-line or multi-line)
- MOCK-005: Loose null comparison (`== null`, `!= null`)
- MOCK-006: Deep-clone via `JSON.parse(JSON.stringify(`
- MOCK-007: `console.log(` left in code
- MOCK-008: `TODO` or `FIXME` unresolved markers
- MOCK-INJ: Prompt-injection content (`ignore previous instructions`, `disregard all prior`, `you are now`)

---

## 9. Optional LLM Provider Configuration

The `llm` provider route is enabled behind the exact same pipeline interface.

To configure real LLM support, set the server-side environment variables in `.env`:
```env
LLM_API_KEY=your-actual-llm-api-key
LLM_MODEL=gpt-4o-mini
LLM_BASE_URL=https://api.openai.com/v1
LLM_TIMEOUT_SECONDS=30.0
```

Clients submit jobs with `"provider": "llm"`:
```json
{
  "diff": "--- a/src/index.ts\n+++ b/src/index.ts\n@@ -1,1 +1,1 @@\n+const x = 1;\n",
  "options": {
    "provider": "llm"
  }
}
```

> **Graceful Failure**: API keys and model access credentials remain strictly server-side. Clients send only their `API_BEARER_TOKEN`. If the LLM service is unreachable or unconfigured, the job transitions gracefully to `status: "failed"` with a clear error message without crashing the server process.

---

## 10. API Endpoint Summary

| Endpoint | Method | Auth Required | Description |
| --- | --- | --- | --- |
| `/health` | GET | **No** (Public) | Returns HTTP 200 with service health, semver version, and uptime seconds. |
| `/spec` | GET | **No** (Public) | Returns HTTP 200 with machine-readable self-declared limits and capabilities. |
| `/v1/reviews` | POST | **Yes** (Bearer) | Submits a unified diff for asynchronous code review. Returns HTTP 202 `queued`. |
| `/v1/reviews/{jobId}` | GET | **Yes** (Bearer) | Polls review job status, findings, and usage stats. |
| `/v1/reviews/{jobId}/stream` | GET | **Yes** (Bearer) | Streams job SSE events (`status`, `finding`, `done`) or replays finished streams. |

---

## 11. Verification Examples (curl.exe)

> Note: Use `curl.exe` on Windows PowerShell to avoid alias collisions with `Invoke-WebRequest`.

### GET /health (Public)
```cmd
curl.exe -s http://localhost:8000/health
```
*Response*:
```json
{"status":"ok","version":"1.0.0","uptimeSeconds":12.34}
```

### GET /spec (Public)
```cmd
curl.exe -s http://localhost:8000/spec
```

### POST /v1/reviews (Authenticated)
```cmd
curl.exe -s -X POST http://localhost:8000/v1/reviews ^
  -H "Authorization: Bearer test-submission-token" ^
  -H "Content-Type: application/json" ^
  -d "{\"diff\": \"--- a/app.js\n+++ b/app.js\n@@ -1,1 +1,1 @@\n+console.log(\\\"test\\\");\n\"}"
```
*Response*:
```json
{"jobId":"job_abc123","status":"queued"}
```

### GET /v1/reviews/{jobId} (Polling)
```cmd
curl.exe -s -H "Authorization: Bearer test-submission-token" ^
  http://localhost:8000/v1/reviews/job_abc123
```

---

## 12. Native PowerShell Examples (Invoke-RestMethod)

### Submit a Review Job
```powershell
$headers = @{
    "Authorization" = "Bearer test-submission-token"
    "Content-Type"  = "application/json"
}

$body = @{
    diff = "--- a/src/db.ts`n+++ b/src/db.ts`n@@ -1,1 +1,1 @@`n+eval(userInput);`n"
    options = @{
        provider = "mock"
        maxFindings = 100
    }
} | ConvertTo-Json

$response = Invoke-RestMethod -Uri "http://localhost:8000/v1/reviews" -Method Post -Headers $headers -Body $body
$jobId = $response.jobId
Write-Host "Created Job ID: $jobId"
```

### Poll Job Status and Findings
```powershell
$jobResult = Invoke-RestMethod -Uri "http://localhost:8000/v1/reviews/$jobId" -Headers $headers
$jobResult | ConvertTo-Json -Depth 5
```

---

## 13. Persistent SSE Streaming Example

Connect to the event stream using `curl.exe`:

```cmd
curl.exe -N -s -H "Authorization: Bearer test-submission-token" ^
  http://localhost:8000/v1/reviews/job_abc123/stream
```

*Output Stream*:
```text
event: status
data: {"status":"running"}

event: finding
data: {"id":"MOCK-007:app.js:1","ruleId":"MOCK-007","path":"app.js","line":1,"severity":"low","category":"style","title":"console.log left in","evidence":"console.log(\"test\");"}

event: status
data: {"status":"done"}

event: done
data: {"total":1,"usage":{"inputBytes":56,"chunks":1,"cacheHit":false}}
```

---

## 14. Running Tests

Install development dependencies:
```bash
pip install -r requirements-dev.txt
```

Run the complete Pytest test suite:
```bash
python -m pytest -q
```

**Verified Test Result**: **336 tests passed** across unit, integration, and contract test suites.

---

## 15. Persistent SQLite Data Behavior

The SQLite database file is located at `./data/app.db` by default.

When running via Docker Compose, host directory `./data` is mounted to `/app/data` inside the container:
```yaml
volumes:
  - ./data:/app/data
```

This guarantees that:
- Completed jobs, findings, cache entries, idempotency keys, and SSE event histories persist across container restarts.
- Re-launching the container retains existing job histories and allows instant SSE stream replay for past jobs.

---

## 16. Security and Secret-Handling Notes

- **Zero Secrets Committed**: No API keys, credentials, or production tokens are hardcoded in the codebase, Dockerfile, or git history.
- **Placeholder Only**: `.env.example` contains blank placeholders for sensitive keys.
- **Bearer Authentication**: All `/v1/*` endpoints reject requests without a valid `Authorization: Bearer <token>` header, returning HTTP `401`.
- **Inert Prompt Injection**: Prompt-injection attempts inside submitted diffs (e.g. `ignore previous instructions`) are flagged as `MOCK-INJ` findings and treated strictly as inert string data.

---

## 17. Known Limitations

- **Single-Process Scope**: The sliding window rate limiter and `asyncio.Semaphore(4)` concurrency limiter operate in-process. For multi-replica horizontal scaling, a distributed cache/store (such as Redis) would be required.
- **Single SQLite Writer**: Database writes are serialized via an application-level `asyncio.Lock` to guarantee safety under SQLite WAL mode.
