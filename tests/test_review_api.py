import json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.db.models import ReviewJob
from app.db.session import AsyncSessionLocal

AUTH_HEADERS = {"Authorization": f"Bearer {settings.api_bearer_token}"}
WRONG_AUTH_HEADERS = {"Authorization": "Bearer wrong-token"}

VALID_DIFF = """--- a/src/index.ts
+++ b/src/index.ts
@@ -1,2 +1,2 @@
 const x = 1;
-console.log(x);
+eval("x + 1");
"""


def test_public_endpoints_unauthenticated(client: TestClient):
    res1 = client.get("/health")
    assert res1.status_code == 200
    res2 = client.get("/spec")
    assert res2.status_code == 200


def test_unauthenticated_v1_routes_return_401(client: TestClient):
    # POST /v1/reviews without auth
    res1 = client.post("/v1/reviews", json={"diff": VALID_DIFF})
    assert res1.status_code == 401
    assert res1.json() == {"error": {"code": "unauthorized", "message": "Missing or malformed Authorization header"}}

    # GET /v1/reviews/{jobId} without auth
    res2 = client.get("/v1/reviews/non-existent-id")
    assert res2.status_code == 401
    assert res2.json() == {"error": {"code": "unauthorized", "message": "Missing or malformed Authorization header"}}

    # Unknown /v1/* route without auth
    res3 = client.get("/v1/unknown-endpoint")
    assert res3.status_code == 401
    assert res3.json() == {"error": {"code": "unauthorized", "message": "Missing or malformed Authorization header"}}

    # Unsupported method on /v1/reviews without auth
    res4 = client.put("/v1/reviews", json={"diff": VALID_DIFF})
    assert res4.status_code == 401
    assert res4.json() == {"error": {"code": "unauthorized", "message": "Missing or malformed Authorization header"}}


def test_invalid_bearer_token_returns_401(client: TestClient):
    # Malformed scheme
    res1 = client.post("/v1/reviews", headers={"Authorization": "Basic 12345"}, json={"diff": VALID_DIFF})
    assert res1.status_code == 401
    assert res1.json()["error"]["code"] == "unauthorized"

    # Empty token
    res2 = client.post("/v1/reviews", headers={"Authorization": "Bearer "}, json={"diff": VALID_DIFF})
    assert res2.status_code == 401
    assert res2.json()["error"]["code"] == "unauthorized"

    # Wrong token
    res3 = client.post("/v1/reviews", headers=WRONG_AUTH_HEADERS, json={"diff": VALID_DIFF})
    assert res3.status_code == 401
    assert res3.json()["error"]["code"] == "unauthorized"

    # Wrong token on GET /v1/reviews/{jobId}
    res4 = client.get("/v1/reviews/some-id", headers=WRONG_AUTH_HEADERS)
    assert res4.status_code == 401
    assert res4.json()["error"]["code"] == "unauthorized"


def test_authenticated_unknown_route_returns_404(client: TestClient):
    res1 = client.get("/v1/unknown-endpoint", headers=AUTH_HEADERS)
    assert res1.status_code == 404
    assert res1.json() == {"error": {"code": "not_found", "message": "Endpoint not found"}}

    res2 = client.post("/v1/unknown-endpoint", headers=AUTH_HEADERS, json={})
    assert res2.status_code == 404
    assert res2.json() == {"error": {"code": "not_found", "message": "Endpoint not found"}}


def test_authenticated_unsupported_method_returns_405(client: TestClient):
    # PUT on /v1/reviews
    res1 = client.put("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF})
    assert res1.status_code == 405
    assert res1.json() == {"error": {"code": "not_found", "message": "Method not allowed"}}

    # POST on /v1/reviews/{jobId}
    res2 = client.post("/v1/reviews/some-job-id", headers=AUTH_HEADERS, json={})
    assert res2.status_code == 405
    assert res2.json() == {"error": {"code": "not_found", "message": "Method not allowed"}}


def test_post_reviews_valid_minimal_request(client: TestClient):
    res = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF})
    assert res.status_code == 202
    data = res.json()
    assert set(data.keys()) == {"jobId", "status"}
    assert data["status"] == "queued"
    assert isinstance(data["jobId"], str)
    assert len(data["jobId"]) > 0


def test_post_reviews_ignores_unknown_fields(client: TestClient):
    res = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={
            "diff": VALID_DIFF,
            "unknown_root_field": "ignore_me",
            "options": {
                "provider": "mock",
                "maxFindings": 50,
                "unknown_option": 123,
            },
        },
    )
    assert res.status_code == 202
    assert "jobId" in res.json()


def test_post_reviews_malformed_json(client: TestClient):
    res = client.post(
        "/v1/reviews",
        headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        content="invalid json {",
    )
    assert res.status_code == 400
    assert res.json() == {"error": {"code": "invalid_json", "message": "Malformed JSON payload"}}


def test_post_reviews_non_object_root_json(client: TestClient):
    # JSON array at root
    res1 = client.post("/v1/reviews", headers=AUTH_HEADERS, json=["not", "an", "object"])
    assert res1.status_code == 400
    assert res1.json()["error"]["code"] == "invalid_json"

    # JSON string at root
    res2 = client.post(
        "/v1/reviews",
        headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        content='"just a string"',
    )
    assert res2.status_code == 400
    assert res2.json()["error"]["code"] == "invalid_json"


def test_post_reviews_payload_size_enforcement(client: TestClient):
    # Valid payload under limit
    res_ok = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF, "padding": "x" * 1000})
    assert res_ok.status_code == 202

    # 1,048,577 bytes: 1 byte over limit
    over_body = "x" * 1048577
    res_too_large = client.post(
        "/v1/reviews",
        headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        content=over_body,
    )
    assert res_too_large.status_code == 413
    assert res_too_large.json()["error"]["code"] == "payload_too_large"


def test_post_reviews_invalid_diff_field_cases(client: TestClient):
    # Missing diff
    res1 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={})
    assert res1.status_code == 422
    assert res1.json()["error"]["code"] == "invalid_diff"

    # Null diff
    res2 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": None})
    assert res2.status_code == 422
    assert res2.json()["error"]["code"] == "invalid_diff"

    # Non-string diff (integer)
    res3 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": 12345})
    assert res3.status_code == 422
    assert res3.json()["error"]["code"] == "invalid_diff"

    # Empty string diff
    res4 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": ""})
    assert res4.status_code == 422
    assert res4.json()["error"]["code"] == "invalid_diff"

    # Whitespace-only diff
    res5 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": "   \n\t  "})
    assert res5.status_code == 422
    assert res5.json()["error"]["code"] == "invalid_diff"

    # Random unparseable diff text
    res6 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": "Not a unified diff payload"})
    assert res6.status_code == 422
    assert res6.json()["error"]["code"] == "invalid_diff"


def test_post_reviews_options_validation_cases(client: TestClient):
    # Options non-object
    res1 = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF, "options": "invalid"})
    assert res1.status_code == 422
    assert res1.json()["error"]["code"] == "invalid_diff"

    # Unsupported provider
    res2 = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": "unsupported_provider"}},
    )
    assert res2.status_code == 422
    assert res2.json()["error"]["code"] == "invalid_diff"

    # Provider null or non-string
    res3 = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"provider": 123}},
    )
    assert res3.status_code == 422
    assert res3.json()["error"]["code"] == "invalid_diff"

    # maxFindings negative
    res4 = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"maxFindings": -10}},
    )
    assert res4.status_code == 422
    assert res4.json()["error"]["code"] == "invalid_diff"

    # maxFindings boolean
    res5 = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"maxFindings": True}},
    )
    assert res5.status_code == 422
    assert res5.json()["error"]["code"] == "invalid_diff"

    # maxFindings string / float / null / array / dict
    for bad_mf in ["100", 12.5, None, [10], {"val": 10}]:
        res = client.post(
            "/v1/reviews",
            headers=AUTH_HEADERS,
            json={"diff": VALID_DIFF, "options": {"maxFindings": bad_mf}},
        )
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "invalid_diff"

    # maxFindings = 0 is valid
    res_zero = client.post(
        "/v1/reviews",
        headers=AUTH_HEADERS,
        json={"diff": VALID_DIFF, "options": {"maxFindings": 0}},
    )
    assert res_zero.status_code == 202


@pytest.mark.asyncio
async def test_synchronous_invalid_diff_rejection_leaves_zero_db_rows(client: TestClient):
    async with AsyncSessionLocal() as session:
        result_before = await session.execute(select(ReviewJob))
        count_before = len(result_before.scalars().all())

    # Issue invalid diff submission
    res = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": "Invalid diff string"})
    assert res.status_code == 422

    # Query DB to assert job count has not increased
    async with AsyncSessionLocal() as session:
        result_after = await session.execute(select(ReviewJob))
        count_after = len(result_after.scalars().all())

    assert count_after == count_before



def test_get_unknown_job_id_returns_404(client: TestClient):
    res = client.get("/v1/reviews/non-existent-uuid-12345", headers=AUTH_HEADERS)
    assert res.status_code == 404
    assert res.json() == {"error": {"code": "not_found", "message": "Job not found"}}


def test_post_reviews_options_null_and_non_dict_validation(client: TestClient):
    # Omitted options -> defaults 202
    res_omitted = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF})
    assert res_omitted.status_code == 202

    # options = {} -> defaults 202
    res_empty = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF, "options": {}})
    assert res_empty.status_code == 202

    # Non-dict options: null, [], "", 0, false -> 422 invalid_diff
    for bad_opt in [None, [], "", 0, False]:
        res = client.post("/v1/reviews", headers=AUTH_HEADERS, json={"diff": VALID_DIFF, "options": bad_opt})
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "invalid_diff"


def test_post_reviews_rejects_nan_and_infinity(client: TestClient):
    h = {**AUTH_HEADERS, "Content-Type": "application/json"}
    bad_bodies = [
        b"NaN",
        b"Infinity",
        b"-Infinity",
        b'{"diff": NaN}',
        b'{"options": {"maxFindings": Infinity}}',
    ]
    for body in bad_bodies:
        res = client.post("/v1/reviews", headers=h, content=body)
        assert res.status_code == 400
        assert res.json() == {"error": {"code": "invalid_json", "message": "Malformed JSON payload"}}


@pytest.mark.parametrize(
    "auth_header,expected_status",
    [
        ("Bearer test-submission-token", 202),
        ("bearer test-submission-token", 202),
        ("Bearer  test-submission-token", 401),
        ("Bearer\ttest-submission-token", 401),
        ("Bearer test-submission-token extra", 401),
        ("Bearer test-submission-token ", 401),
        (" Bearer test-submission-token", 401),
        ("Bearer", 401),
        ("Bearer ", 401),
        ("Basic test-submission-token", 401),
    ],
)
def test_strict_authorization_header_syntax(client: TestClient, auth_header: str, expected_status: int):
    res = client.post("/v1/reviews", headers={"Authorization": auth_header}, json={"diff": VALID_DIFF})
    assert res.status_code == expected_status
    if expected_status == 401:
        assert res.json()["error"]["code"] == "unauthorized"


def test_startup_token_fail_fast():
    from app.config import Settings
    from app.main import lifespan
    from fastapi import FastAPI

    for bad_token in ["", "   ", "\t\n"]:
        s = Settings(api_bearer_token=bad_token)
        app_inst = FastAPI(lifespan=lifespan)

        import app.main as main_mod
        old_settings = main_mod.settings
        main_mod.settings = s
        try:
            with pytest.raises(RuntimeError, match="API_BEARER_TOKEN configuration must be non-empty"):
                with TestClient(app_inst):
                    pass
        finally:
            main_mod.settings = old_settings
