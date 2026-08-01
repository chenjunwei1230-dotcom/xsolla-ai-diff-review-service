import json
import logging
import pytest
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db.models import ReviewJob, SSEEvent
from app.db.session import AsyncSessionLocal
from app.providers import BaseProvider, get_provider
from app.providers.llm import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnexpectedError,
)
from app.providers.mock import MockProvider
from app.providers.models import Finding
from app.services.cache_service import compute_cache_key
from app.services.diff_parser import parse_unified_diff

AUTH_HEADERS = {"Authorization": f"Bearer {settings.api_bearer_token}"}

VALID_DIFF = """--- a/src/index.ts
+++ b/src/index.ts
@@ -1,2 +1,2 @@
 const x = 1;
-console.log(x);
+eval("x + 1");
"""


def _make_openai_response(content: str, status_code: int = 200) -> httpx.Response:
    body = {
        "id": "chatcmpl-123",
        "object": "chat.completion",
        "created": 1677652288,
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                },
                "finish_reason": "stop",
            }
        ],
    }
    return httpx.Response(status_code=status_code, json=body)


# 1. get_provider("llm") returns LLMProvider
def test_provider_registry_routes_llm():
    provider = get_provider("llm")
    assert isinstance(provider, LLMProvider)


# 2. get_provider("mock") still returns MockProvider
def test_provider_registry_routes_mock():
    provider = get_provider("mock")
    assert isinstance(provider, MockProvider)


# 3. successful mocked response creates exact Finding objects
def test_successful_mocked_response_creates_exact_finding_objects(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key-123")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    findings_json = json.dumps({
        "findings": [
            {
                "ruleId": "LLM-001",
                "path": "src/index.ts",
                "line": 2,
                "severity": "critical",
                "category": "security",
                "title": "eval usage",
                "evidence": 'eval("x + 1");',
            }
        ]
    })

    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key-123"
        return _make_openai_response(findings_json)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    findings = provider.analyze(parsed)
    assert len(findings) == 1
    f = findings[0]
    assert f.id == "LLM-001:src/index.ts:2"
    assert f.ruleId == "LLM-001"
    assert f.path == "src/index.ts"
    assert f.line == 2
    assert f.severity == "critical"
    assert f.category == "security"
    assert f.title == "eval usage"
    assert f.evidence == 'eval("x + 1");'


# 4. successful job flows through finalization and maxFindings
def test_successful_job_flows_through_finalization_and_max_findings(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key-123")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    findings_json = json.dumps({
        "findings": [
            {
                "ruleId": "LLM-002",
                "path": "src/b.ts",
                "line": 10,
                "severity": "high",
                "category": "correctness",
                "title": "Issue B",
                "evidence": "ev B",
            },
            {
                "ruleId": "LLM-001",
                "path": "src/a.ts",
                "line": 5,
                "severity": "medium",
                "category": "style",
                "title": "Issue A",
                "evidence": "ev A",
            },
        ]
    })

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(findings_json)

    transport = httpx.MockTransport(mock_handler)

    from app.services.chunk_analysis import analyze_diff_in_chunks
    parsed = parse_unified_diff(VALID_DIFF)
    provider = LLMProvider(transport=transport)

    chunk_res = analyze_diff_in_chunks(
        parsed_diff=parsed,
        provider=provider,
        max_findings=1,
    )
    assert len(chunk_res.findings) == 1
    # Sorted by path ("src/a.ts" < "src/b.ts"), so src/a.ts comes first
    assert chunk_res.findings[0].path == "src/a.ts"


# 5. missing API key causes failed job
@pytest.mark.asyncio
async def test_missing_api_key_causes_failed_job(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
    )
    assert res.status_code == 202
    job_id = res.json()["jobId"]

    # Poll until job finishes processing
    import asyncio
    for _ in range(50):
        await asyncio.sleep(0.05)
        async with AsyncSessionLocal() as session:
            db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = db_res.scalar_one_or_none()
            if job and job.status in ("done", "failed"):
                assert job.status == "failed"
                assert job.failure_message == "LLM provider is not configured"
                break


# 6. missing model causes failed job
@pytest.mark.asyncio
async def test_missing_model_causes_failed_job(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key-123")
    monkeypatch.setattr(settings, "llm_model", "")

    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
    )
    assert res.status_code == 202
    job_id = res.json()["jobId"]

    import asyncio
    for _ in range(50):
        await asyncio.sleep(0.05)
        async with AsyncSessionLocal() as session:
            db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = db_res.scalar_one_or_none()
            if job and job.status in ("done", "failed"):
                assert job.status == "failed"
                assert job.failure_message == "LLM provider is not configured"
                break


# 7. POST returns 202 before background failure
def test_post_returns_202_before_background_failure(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
    )
    assert res.status_code == 202
    data = res.json()
    assert "jobId" in data
    assert data["status"] == "queued"


# 8. connection failure is sanitized
def test_connection_failure_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Failed to establish a connection to api.openai.com", request=request)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMConnectionError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider service unreachable"


# 9. timeout is sanitized
def test_timeout_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("Request timed out", request=request)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMTimeoutError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider request timed out"


# 10. 401/403 authentication failure is sanitized
def test_auth_failure_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "invalid-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "Invalid API Key", "type": "invalid_request_error"}})

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMAuthenticationError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider authentication failed"


# 11. 429 rate-limit failure is sanitized
def test_rate_limit_failure_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMRateLimitError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider rate limit exceeded"


# 12. HTTP 5xx is sanitized
def test_http_5xx_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Error")

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMUnexpectedError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider encountered an error"


# 13. empty response fails safely
def test_empty_response_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response("")

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 14. invalid JSON fails safely
def test_invalid_json_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response("This is not JSON content")

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 15. text outside JSON fails safely
def test_text_outside_json_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response('Here is your analysis:\n{"findings": []}\nHope this helps!')

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 16. missing finding fields fail safely
def test_missing_finding_fields_fail_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    bad_json = json.dumps({"findings": [{"ruleId": "LLM-001"}]})  # missing path, line, severity...

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(bad_json)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 17. unsupported severity fails safely
def test_unsupported_severity_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    bad_json = json.dumps({
        "findings": [
            {
                "ruleId": "R1",
                "path": "a.ts",
                "line": 1,
                "severity": "super_critical",
                "category": "security",
                "title": "T",
                "evidence": "E",
            }
        ]
    })

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(bad_json)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 18. unsupported category fails safely
def test_unsupported_category_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    bad_json = json.dumps({
        "findings": [
            {
                "ruleId": "R1",
                "path": "a.ts",
                "line": 1,
                "severity": "high",
                "category": "unknown_category",
                "title": "T",
                "evidence": "E",
            }
        ]
    })

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(bad_json)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 19. invalid line type/value fails safely
def test_invalid_line_type_value_fails_safely(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    bad_json = json.dumps({
        "findings": [
            {
                "ruleId": "R1",
                "path": "a.ts",
                "line": "1",  # string line number instead of integer
                "severity": "high",
                "category": "security",
                "title": "T",
                "evidence": "E",
            }
        ]
    })

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(bad_json)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


# 20. exactly one failed SSE status event is persisted
@pytest.mark.asyncio
async def test_exactly_one_failed_sse_status_event_is_persisted(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
    )
    assert res.status_code == 202
    job_id = res.json()["jobId"]

    import asyncio
    for _ in range(50):
        await asyncio.sleep(0.05)
        async with AsyncSessionLocal() as session:
            db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = db_res.scalar_one_or_none()
            if job and job.status in ("done", "failed"):
                break

    async with AsyncSessionLocal() as session:
        events_res = await session.execute(
            select(SSEEvent).where(SSEEvent.job_id == job_id, SSEEvent.event_type == "status")
        )
        events = events_res.scalars().all()
        failed_events = [e for e in events if '"status":"failed"' in e.data or '"status": "failed"' in e.data]
        assert len(failed_events) == 1


# 21. API key is absent from response, job error, SSE payload, and logs
@pytest.mark.asyncio
async def test_api_key_absent_from_responses_job_records_sse_payloads_and_logs(client: TestClient, monkeypatch, caplog):
    secret_key = "super-secret-key-99999"
    monkeypatch.setattr(settings, "llm_api_key", secret_key)
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Unauthorized key super-secret-key-99999"})

    # Patch LLMProvider to use mock transport inside background task
    orig_get_provider = get_provider
    def custom_get_provider(provider_type: str = "mock"):
        if provider_type == "llm":
            return LLMProvider(transport=httpx.MockTransport(mock_handler))
        return orig_get_provider(provider_type)

    monkeypatch.setattr("app.services.review_jobs.get_provider", custom_get_provider)

    with caplog.at_level(logging.DEBUG):
        res = client.post(
            "/v1/reviews",
            headers=AUTH_HEADERS,
            json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
        )
        assert res.status_code == 202
        job_id = res.json()["jobId"]
        assert secret_key not in res.text

        import asyncio
        for _ in range(50):
            await asyncio.sleep(0.05)
            async with AsyncSessionLocal() as session:
                db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = db_res.scalar_one_or_none()
                if job and job.status in ("done", "failed"):
                    assert secret_key not in (job.failure_message or "")
                    break

        # Check GET /v1/reviews/{jobId}
        get_res = client.get(f"/v1/reviews/{job_id}", headers=AUTH_HEADERS)
        assert secret_key not in get_res.text

        # Check SSE events in DB
        async with AsyncSessionLocal() as session:
            events_res = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id))
            events = events_res.scalars().all()
            for ev in events:
                assert secret_key not in ev.data

        # Check captured logs
        for record in caplog.records:
            assert secret_key not in record.getMessage()


# 22. client payload cannot override the server API key
def test_client_payload_cannot_override_the_server_api_key(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={
            "diff": VALID_DIFF,
            "options": {
                "provider": "llm",
                "LLM_API_KEY": "hacked-client-key",
                "llm_api_key": "hacked-client-key",
            },
        },
    )
    assert res.status_code == 202
    assert settings.llm_api_key == ""


# 23. mock and llm cache entries remain isolated by provider
def test_mock_and_llm_cache_entries_remain_isolated_by_provider():
    key_mock = compute_cache_key(VALID_DIFF, provider="mock", max_findings=100)
    key_llm = compute_cache_key(VALID_DIFF, provider="llm", max_findings=100)
    assert key_mock != key_llm


# 24. MockProvider regression behavior remains unchanged
@pytest.mark.asyncio
async def test_mock_provider_regression_behavior_remains_unchanged(client: TestClient):
    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "mock"}},
    )
    assert res.status_code == 202
    job_id = res.json()["jobId"]

    import asyncio
    for _ in range(50):
        await asyncio.sleep(0.05)
        async with AsyncSessionLocal() as session:
            db_res = await session.execute(
                select(ReviewJob).options(selectinload(ReviewJob.findings)).where(ReviewJob.job_id == job_id)
            )
            job = db_res.scalar_one_or_none()
            if job and job.status == "done":
                assert job.chunk_count == 1
                assert len(job.findings) == 1
                assert job.findings[0].rule_id == "MOCK-001"
                break


# 25. Focused strict markdown fence validation tests
def test_valid_exact_json_block_accepted(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    valid_block = "```json\n{\"findings\": []}\n```"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(valid_block)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    findings = provider.analyze(parsed)
    assert len(findings) == 0


def test_python_markdown_block_rejected(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    python_block = "```python\n{\"findings\": []}\n```"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(python_block)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


def test_plain_unlabelled_fence_rejected(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    unlabelled_block = "```\n{\"findings\": []}\n```"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(unlabelled_block)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


def test_json_extra_fence_rejected(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    extra_fence = "```json extra\n{\"findings\": []}\n```"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(extra_fence)

    transport = httpx.MockTransport(mock_handler)
    provider = LLMProvider(transport=transport)
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info:
        provider.analyze(parsed)
    assert str(exc_info.value) == "LLM provider returned malformed response"


def test_text_before_or_after_valid_json_block_rejected(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    text_before = "Here is the result:\n```json\n{\"findings\": []}\n```"
    text_after = "```json\n{\"findings\": []}\n```\nHope this helps!"

    def mock_handler_before(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(text_before)

    provider_before = LLMProvider(transport=httpx.MockTransport(mock_handler_before))
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMResponseError) as exc_info_before:
        provider_before.analyze(parsed)
    assert str(exc_info_before.value) == "LLM provider returned malformed response"

    def mock_handler_after(request: httpx.Request) -> httpx.Response:
        return _make_openai_response(text_after)

    provider_after = LLMProvider(transport=httpx.MockTransport(mock_handler_after))

    with pytest.raises(LLMResponseError) as exc_info_after:
        provider_after.analyze(parsed)
    assert str(exc_info_after.value) == "LLM provider returned malformed response"


# 26. Exception chaining suppression and logging safety tests
def test_timeout_suppresses_upstream_exception_chaining(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("Internal Socket Connection Timeout Detail 999", request=request)

    provider = LLMProvider(transport=httpx.MockTransport(mock_handler))
    parsed = parse_unified_diff(VALID_DIFF)

    with pytest.raises(LLMTimeoutError) as exc_info:
        provider.analyze(parsed)

    assert str(exc_info.value) == "LLM provider request timed out"
    assert exc_info.value.__cause__ is None


@pytest.mark.asyncio
async def test_logs_do_not_contain_raw_upstream_exception_or_api_key_or_error_traceback(client: TestClient, monkeypatch, caplog):
    secret_key = "super-secret-key-xyz"
    raw_error_text = "Internal Socket Connection Timeout Detail 999"

    monkeypatch.setattr(settings, "llm_api_key", secret_key)
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException(raw_error_text, request=request)

    orig_get_provider = get_provider
    def custom_get_provider(provider_type: str = "mock"):
        if provider_type == "llm":
            return LLMProvider(transport=httpx.MockTransport(mock_handler))
        return orig_get_provider(provider_type)

    monkeypatch.setattr("app.services.review_jobs.get_provider", custom_get_provider)

    with caplog.at_level(logging.DEBUG):
        res = client.post(
            "/v1/reviews",
            headers=AUTH_HEADERS,
            json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
        )
        assert res.status_code == 202
        job_id = res.json()["jobId"]

        import asyncio
        for _ in range(50):
            await asyncio.sleep(0.05)
            async with AsyncSessionLocal() as session:
                db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = db_res.scalar_one_or_none()
                if job and job.status in ("done", "failed"):
                    assert job.status == "failed"
                    assert job.failure_message == "LLM provider request timed out"
                    break

        error_level_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(error_level_records) == 0

        for record in caplog.records:
            msg = record.getMessage()
            assert secret_key not in msg
            assert raw_error_text not in msg


@pytest.mark.asyncio
async def test_normal_unexpected_internal_exception_uses_generic_message_and_logs_exception(client: TestClient, monkeypatch, caplog):
    class BadProvider(BaseProvider):
        def analyze(self, diff):
            raise RuntimeError("Unexpected DB crash detail 777")

    orig_get_provider = get_provider
    def custom_get_provider(provider_type: str = "mock"):
        if provider_type == "llm":
            return BadProvider()
        return orig_get_provider(provider_type)

    monkeypatch.setattr("app.services.review_jobs.get_provider", custom_get_provider)

    with caplog.at_level(logging.DEBUG):
        res = client.post(
            "/v1/reviews",
            headers=AUTH_HEADERS,
            json={"diff": VALID_DIFF, "options": {"provider": "llm"}},
        )
        assert res.status_code == 202
        job_id = res.json()["jobId"]

        import asyncio
        for _ in range(50):
            await asyncio.sleep(0.05)
            async with AsyncSessionLocal() as session:
                db_res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = db_res.scalar_one_or_none()
                if job and job.status in ("done", "failed"):
                    assert job.status == "failed"
                    assert job.failure_message == "Job processing failed due to internal error"
                    break

        error_level_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(error_level_records) >= 1
