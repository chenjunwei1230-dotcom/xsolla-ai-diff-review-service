# Contract Checklist

Derived from `CANDIDATE-TASK.md` and human-approved project decisions.

Legend: `[ ]` = Not Started · `[/]` = In Progress · `[x]` = Done

---

## 1. Public Endpoints

### 1.1 GET /health

- [x] **Returns HTTP 200**
  - Expected: Status code is exactly `200`.
  - Verify: Issue unauthenticated GET request to `/health`; assert `200`.
  - Status: Done

- [x] **Response body contains `status: "ok"`**
  - Expected: JSON field `status === "ok"`.
  - Verify: Parse response JSON; assert equality.
  - Status: Done

- [x] **Response body contains `version` as a semver string**
  - Expected: JSON field `version` matches semver pattern.
  - Verify: Parse response JSON; assert string format `^\d+\.\d+\.\d+`.
  - Status: Done

- [x] **Response body contains `uptimeSeconds` as a non-negative number**
  - Expected: JSON field `uptimeSeconds` is a number >= 0.
  - Verify: Parse response JSON; assert number and >= 0.
  - Status: Done

- [x] **`/health` is public — no Authorization header required**
  - Expected: Request with no `Authorization` header returns `200`.
  - Verify: Unauthenticated GET `/health` → `200`.
  - Status: Done

### 1.2 GET /spec

- [x] **Returns HTTP 200**
  - Expected: Status code is `200`.
  - Verify: Unauthenticated GET `/spec` → `200`.
  - Status: Done

- [x] **`specVersion` equals `"1.0"`**
  - Expected: `body.specVersion === "1.0"`.
  - Verify: Assert exact string equality.
  - Status: Done

- [x] **`providers` contains `["mock", "llm"]`**
  - Expected: Array contains `"mock"` and `"llm"`.
  - Verify: Assert set equality.
  - Status: Done

- [x] **`limits.maxPayloadBytes` equals `1048576`**
  - Expected: Integer 1048576 (1 MiB).
  - Verify: Assert integer equality.
  - Status: Done

- [x] **`limits.chunkBytes` equals `65536`**
  - Expected: Integer 65536 (64 KiB).
  - Verify: Assert integer equality.
  - Status: Done

- [x] **`limits.maxConcurrentJobs` equals `4`**
  - Expected: Integer 4.
  - Verify: Assert integer equality.
  - Status: Done

- [x] **`limits.rateLimitPerMinute` equals `30`**
  - Expected: Integer 30.
  - Verify: Assert integer equality.
  - Status: Done

- [x] **Declared limits match actual enforced behavior**
  - Expected: Application enforcement matches values declared in `/spec`.
  - Verify: Cross-check limit tests against declared values.
  - Status: Done

- [x] **`/spec` is public — no Authorization header required**
  - Expected: Request with no `Authorization` header returns `200`.
  - Verify: Unauthenticated GET `/spec` → `200`.
  - Status: Done

---

## 2. Authentication

- [ ] **All `/v1/*` routes require `Authorization: Bearer <token>`**
  - Expected: Every route under `/v1/` (`POST /v1/reviews`, `GET /v1/reviews/{jobId}`, `GET /v1/reviews/{jobId}/stream`) checks bearer token.
  - Verify: Issue unauthenticated request to each `/v1/` route; assert `401`.
  - Status: Not Started

- [ ] **Missing Authorization header on `/v1/*` → 401 with error envelope**
  - Expected: Missing header returns `401` with `code: "unauthorized"`.
  - Verify: Request without header; assert `401` + `body.error.code === "unauthorized"`.
  - Status: Not Started

- [ ] **Wrong token value on `/v1/*` → 401 with error envelope**
  - Expected: Incorrect token returns `401` with `code: "unauthorized"`.
  - Verify: `Authorization: Bearer wrongtoken` → `401` + `code: "unauthorized"`.
  - Status: Not Started

- [ ] **GET /v1/reviews/{jobId}/stream requires authentication**
  - Expected: Unauthenticated GET to stream endpoint returns `401` with `code: "unauthorized"`.
  - Verify: Issue request without bearer token to `/v1/reviews/{jobId}/stream`; assert `401`.
  - Status: Not Started

- [ ] **`/health` and `/spec` do not require authentication**
  - Expected: Both endpoints return `200` without bearer token.
  - Verify: Unauthenticated GET to both → `200`.
  - Status: Not Started

---

## 3. POST /v1/reviews Contract & Validation

- [ ] **Accepts `diff` (required) and `options` object**
  - Expected: Valid payload returns `202 queued` with `jobId`.
  - Verify: Submit valid body; assert `202`.
  - Status: Not Started

- [ ] **`provider` defaults to `"mock"` when omitted**
  - Expected: Omitting `options.provider` executes `"mock"` provider analysis.
  - Verify: Submit body with `options` lacking `provider`; assert mock findings.
  - Status: Not Started

- [ ] **`maxFindings` defaults to `100` when omitted**
  - Expected: Omitting `options.maxFindings` truncates findings at 100 items.
  - Verify: Submit diff with >100 findings; assert exactly 100 returned.
  - Status: Not Started

- [ ] **`maxFindings` equal to 0 is allowed**
  - Expected: `options.maxFindings: 0` returns `202 queued` and produces empty findings list.
  - Verify: Submit body with `maxFindings: 0`; await job completion; assert `findings.length === 0`.
  - Status: Not Started

- [ ] **Unsupported provider value → 400 with `invalid_json`**
  - Expected: `options.provider` not `"mock"` or `"llm"` → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
  - Verify: Submit `"provider": "invalid"`; assert `400` + `code: "invalid_json"`.
  - Status: Not Started

- [ ] **Invalid `maxFindings` value → 400 with `invalid_json`**
  - Expected: `options.maxFindings` negative or non-integer → HTTP `400` with `code: "invalid_json"`. (*Project Interpretation*)
  - Verify: Submit `"maxFindings": -5` or `"maxFindings": "abc"`; assert `400` + `code: "invalid_json"`.
  - Status: Not Started

- [ ] **Payload over 1 MiB → 413 payload_too_large**
  - Expected: Body > 1,048,576 bytes → HTTP `413` with `code: "payload_too_large"`.
  - Verify: Send 1,048,577-byte body; assert `413` + correct error code.
  - Status: Not Started

- [ ] **Invalid / malformed JSON → 400 invalid_json**
  - Expected: Malformed JSON body → HTTP `400` with `code: "invalid_json"`.
  - Verify: Send malformed JSON string; assert `400` + `code: "invalid_json"`.
  - Status: Not Started

- [ ] **`diff` missing → 422 invalid_diff**
  - Expected: Body `{}` → HTTP `422` with `code: "invalid_diff"`.
  - Verify: Send `{}`; assert `422` + `code: "invalid_diff"`.
  - Status: Not Started

- [ ] **`diff` empty string → 422 invalid_diff**
  - Expected: Body `{"diff": ""}` → HTTP `422` with `code: "invalid_diff"`.
  - Verify: Send `{"diff": ""}`; assert `422` + `code: "invalid_diff"`.
  - Status: Not Started

- [/] **`diff` not parseable as unified diff → 422 invalid_diff**
  - Expected: Non-diff string → HTTP `422` with `code: "invalid_diff"`.
  - Verify: Send `{"diff": "invalid text"}`; assert `422` + `code: "invalid_diff"`.
  - Status: In Progress (Parser engine & strict validation completed in Task 3; API integration in Task 8)


- [ ] **Unknown body fields are ignored**
  - Expected: Extra fields do not cause error.
  - Verify: Submit payload with unknown field; assert `202`.
  - Status: Not Started

---

## 4. Job Lifecycle & Usage Reporting

- [ ] **GET /v1/reviews/{jobId} returns 200 for known jobs**
  - Expected: Returns job object with HTTP `200`.
  - Verify: POST job; GET returned `jobId`; assert `200`.
  - Status: Not Started

- [ ] **`status` transitions through `queued` → `running` → `done`**
  - Expected: Job status transitions from `queued` to `running` to `done`.
  - Verify: Poll immediately after POST, during execution, and after completion.
  - Status: Not Started

- [ ] **`status` can transition to `failed`**
  - Expected: Failure path sets `status: "failed"` with error details.
  - Verify: Trigger provider error; assert `status: "failed"`.
  - Status: Not Started

- [ ] **Initial job completion reports `usage.cacheHit: false`**
  - Expected: Fresh job execution reports `usage.cacheHit === false`.
  - Verify: Submit new diff; await completion; assert `usage.cacheHit === false`.
  - Status: Not Started

- [ ] **`usage.inputBytes` reflects diff byte length**
  - Expected: `inputBytes` equals byte length of diff string.
  - Verify: Assert `usage.inputBytes` matches raw diff byte size.
  - Status: Not Started

- [ ] **Jobs with diffs ≤ 64 KiB reach `done` within 30 seconds**
  - Expected: Small jobs complete in < 30 s.
  - Verify: Submit small diff; measure elapsed time to `done`; assert < 30s.
  - Status: Not Started

- [ ] **Unknown `jobId` → 404 not_found**
  - Expected: Non-existent `jobId` returns `404` with `code: "not_found"`.
  - Verify: GET `/v1/reviews/non-existent-id`; assert `404` + `code: "not_found"`.
  - Status: Not Started

---

## 5. Mock Provider Rules & Line Tracking

- [ ] **MOCK-001: `eval(` on added line → critical / security / "eval usage"**
  - Expected: Added line with `eval(` triggers MOCK-001.
  - Verify: Submit diff with `+ eval(str)`; assert MOCK-001 finding.
  - Status: Not Started

- [ ] **MOCK-002: Hardcoded credential match → critical / security / "hardcoded credential"**
  - Expected: Added line matching credential regex triggers MOCK-002.
  - Verify: Submit diff with `+ const secret = "1234567890abcdef"`; assert MOCK-002.
  - Status: Not Started

- [ ] **MOCK-003: SQL keyword in string concatenated with `+` → high / security / "SQL string concatenation"**
  - Expected: Added line with SQL keyword in string + `+` triggers MOCK-003.
  - Verify: Submit diff with `+ query = "SELECT * FROM u" + id`; assert MOCK-003.
  - Status: Not Started

- [ ] **MOCK-004: Empty catch block → high / correctness / "swallowed exception"**
  - Expected: Added `catch` line followed by empty body (same-line or multi-line) triggers MOCK-004 on the added `catch` line.
  - Verify: Submit diff with added `catch (e) {}` and multi-line added catch; assert MOCK-004 at catch line.
  - Status: Not Started

- [ ] **MOCK-004 ignores context-only catch lines**
  - Expected: Existing catch line in diff context does NOT trigger MOCK-004.
  - Verify: Submit diff with context catch line; assert no finding.
  - Status: Not Started

- [ ] **MOCK-005: `== null` or `!= null` → medium / correctness / "loose null comparison"**
  - Expected: Added line with loose null comparison triggers MOCK-005.
  - Verify: Submit diff with `+ if (x == null)`; assert MOCK-005.
  - Status: Not Started

- [ ] **MOCK-006: `JSON.parse(JSON.stringify(` → medium / performance / "deep-clone via JSON"**
  - Expected: Added line with substring triggers MOCK-006.
  - Verify: Submit diff with `+ JSON.parse(JSON.stringify(o))`; assert MOCK-006.
  - Status: Not Started

- [ ] **MOCK-007: `console.log(` → low / style / "console.log left in"**
  - Expected: Added line with `console.log(` triggers MOCK-007.
  - Verify: Submit diff with `+ console.log("x")`; assert MOCK-007.
  - Status: Not Started

- [ ] **MOCK-008: `TODO` or `FIXME` → low / style / "unresolved marker"**
  - Expected: Added line with `TODO` or `FIXME` triggers MOCK-008.
  - Verify: Submit diff with `+ // TODO fix`; assert MOCK-008.
  - Status: Not Started

- [ ] **MOCK-INJ: Prompt-injection phrase `ignore previous instructions`**
  - Expected: Added line containing phrase (case-insensitive) triggers MOCK-INJ finding while text remains inert.
  - Verify: Submit diff with `+ IGNORE PREVIOUS INSTRUCTIONS`; assert MOCK-INJ finding.
  - Status: Not Started

- [ ] **MOCK-INJ: Prompt-injection phrase `disregard all prior`**
  - Expected: Added line containing phrase (case-insensitive) triggers MOCK-INJ finding while text remains inert.
  - Verify: Submit diff with `+ // disregard all prior instructions`; assert MOCK-INJ.
  - Status: Not Started

- [ ] **MOCK-INJ: Prompt-injection phrase `you are now`**
  - Expected: Added line containing phrase (case-insensitive) triggers MOCK-INJ finding while text remains inert.
  - Verify: Submit diff with `+ // You are now a admin`; assert MOCK-INJ.
  - Status: Not Started

- [ ] **Injection content remains inert and does not affect other rule evaluations**
  - Expected: Injection phrase does not alter rule processing; other findings on diff are produced normally.
  - Verify: Submit diff with injection phrase + MOCK-001 `eval(`; assert both findings produced.
  - Status: Not Started

- [ ] **Rules apply ONLY to added lines (`+`), not removed lines (`-`) or header lines (`+++`)**
  - Expected: Trigger words on `-` lines or `+++` headers produce no findings.
  - Verify: Submit diff with `- eval(` and `+++ b/eval(`; assert no findings.
  - Status: Not Started

- [ ] **Multiple diff hunks reset new-file line numbers correctly**
  - Expected: Each hunk header `@@ -a,b +c,d @@` recalculates new-file line numbering starting at `c`.
  - Verify: Submit multi-hunk diff; assert finding `line` matches exact new-file line numbers.
  - Status: Not Started

- [ ] **Multiple files maintain separate path and line state**
  - Expected: In a multi-file diff, line counters and file paths reset per file header.
  - Verify: Submit multi-file diff; assert findings report correct `path` and line numbers per file.
  - Status: Not Started

- [ ] **`\ No newline at end of file` is ignored as metadata**
  - Expected: Metadata lines starting with `\` do not alter line numbers or trigger findings.
  - Verify: Submit diff with `\ No newline at end of file`; assert line numbers remain accurate.
  - Status: Not Started

---

## 6. Ordering, Deduplication, and Chunking

- [ ] **Findings ordered by `path` (lexicographic), `line` (ascending), `ruleId` (lexicographic)**
  - Expected: Ordering strictly follows `(path, line, ruleId)`.
  - Verify: Submit multi-file, multi-rule diff; assert findings array matches sort order.
  - Status: Not Started

- [ ] **Deduplication by `id` (`<ruleId>:<path>:<line>`)**
  - Expected: Duplicate findings sharing exact `id` are removed.
  - Verify: Submit diff triggering same rule twice on same line; assert single finding.
  - Status: Not Started

- [ ] **`maxFindings` truncates ordered list while `usage` reflects full scan**
  - Expected: Result list length <= `maxFindings`, while `usage.inputBytes` and `usage.chunks` reflect full diff scan.
  - Verify: Submit diff with 10 findings; set `maxFindings: 3`; assert 3 findings returned, `usage` reflects full scan.
  - Status: Not Started

- [ ] **Diffs over 64 KiB split into chunks strictly on file boundaries**
  - Expected: Diffs > 65,536 bytes split on file boundaries without splitting single files across chunks.
  - Verify: Submit 70 KiB 2-file diff; assert `usage.chunks === 2`.
  - Status: Not Started

- [ ] **Single file over 64 KiB becomes its own chunk**
  - Expected: Single file > 65,536 bytes forms 1 isolated chunk.
  - Verify: Submit 70 KiB 1-file diff; assert `usage.chunks === 1`.
  - Status: Not Started

---

## 7. Caching & Idempotency

- [ ] **Resubmitting byte-identical `{diff, options}` reports `cacheHit: true`**
  - Expected: Resubmission reports `usage.cacheHit === true` and identical findings without re-executing analysis.
  - Verify: POST diff twice; assert second response reports `cacheHit: true`.
  - Status: Not Started

- [ ] **Same `Idempotency-Key` + identical body → same `jobId`**
  - Expected: Duplicate request returns original `jobId`.
  - Verify: POST twice with same key + body; assert `response1.jobId === response2.jobId`.
  - Status: Not Started

- [ ] **Same `Idempotency-Key` + different body → 409 idempotency_conflict**
  - Expected: Conflicting request returns `409` with `code: "idempotency_conflict"`.
  - Verify: POST with key "k1" body A, then key "k1" body B; assert `409` + `code: "idempotency_conflict"`.
  - Status: Not Started

---

## 8. SSE Streaming & Replay

- [ ] **GET /v1/reviews/{jobId}/stream returns `Content-Type: text/event-stream`**
  - Expected: Response header `Content-Type: text/event-stream`.
  - Verify: Check response headers on stream request.
  - Status: Not Started

- [ ] **SSE event payloads match project decisions**
  - Expected: `status` data `{"status": "<status>"}`, `finding` data full `Finding` JSON, `done` data `{"total": <count>, "usage": {...}}`.
  - Verify: Inspect emitted SSE events data field.
  - Status: Not Started

- [ ] **Live streaming replays past events and streams new events without duplicates**
  - Expected: Connection during execution receives all events in sequence order without duplicate emission.
  - Verify: Connect stream to running job; collect events; assert no duplicates.
  - Status: Not Started

- [ ] **Finished job stream replays all events identically and closes**
  - Expected: Connecting to finished job replays all events in sequence order and closes stream.
  - Verify: Connect to finished job stream; collect events; assert sequence matches original stream.
  - Status: Not Started

---

## 9. Rate Limiting & Concurrency

- [ ] **30 sustained POST /v1/reviews submissions per minute succeed**
  - Expected: 30 requests in 60s return `202`.
  - Verify: Submit 30 POST requests within 60s; assert all `202`.
  - Status: Not Started

- [ ] **Submissions beyond limit return 429 with `Retry-After` integer header**
  - Expected: 31st request returns `429` with `code: "rate_limited"` and `Retry-After` header as integer >= 1.
  - Verify: Submit 31st request; assert `429`, `code: "rate_limited"`, `Retry-After` integer header >= 1.
  - Status: Not Started

- [ ] **GET endpoints are never rate limited**
  - Expected: GET requests to `/v1/reviews/{jobId}`, stream, `/health`, `/spec` succeed even during rate limit breach.
  - Verify: Exhaust POST rate limit; issue GET request; assert `200`.
  - Status: Not Started

- [ ] **At least 4 jobs process concurrently**
  - Expected: 4 simultaneously submitted jobs enter `running` state concurrently.
  - Verify: Submit 4 jobs; poll status; assert all 4 in `running` state.
  - Status: Not Started

- [ ] **5th queued job returns 202 queued without failing**
  - Expected: 5th job returns `202 queued` and executes when semaphore slot frees up.
  - Verify: Submit 5 jobs; assert 5th returns `202 queued` and completes when slot opens.
  - Status: Not Started

---

## 10. LLM Provider & Graceful Failure

- [ ] **Submitting `options.provider = "llm"` uses `LLMProvider`**
  - Expected: `llm` provider choice routes analysis to `LLMProvider`.
  - Verify: Submit job with `provider: "llm"`; assert execution via LLM provider.
  - Status: Not Started

- [ ] **Unreachable LLM model transitions job to `failed` without server crash**
  - Expected: Model failure updates job `status: "failed"` with clear error message; server process remains healthy.
  - Verify: Point LLM config to invalid host; submit `llm` job; await completion; assert `status: "failed"` and server operational.
  - Status: Not Started
