import json
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.config import settings
from app.errors import (
    InternalError,
    InvalidDiffError,
    InvalidJsonError,
    NotFoundError,
    PayloadTooLargeError,
)
from app.services.background_tasks import BackgroundTaskManager
from app.services.review_jobs import (
    create_queued_job,
    get_job_by_id,
    submit_job_to_manager,
)

class NonStandardJsonConstantError(ValueError):
    pass


def _reject_json_constant(value: str):
    raise NonStandardJsonConstantError(f"Non-standard JSON constant '{value}' is not allowed")


router = APIRouter(prefix="/v1/reviews", tags=["reviews"])


@router.post("", status_code=status.HTTP_202_ACCEPTED)
@router.post("/", status_code=status.HTTP_202_ACCEPTED, include_in_schema=False)
async def submit_review(request: Request) -> JSONResponse:
    """
    POST /v1/reviews endpoint.
    Measures raw HTTP request body size, decodes JSON, strictly validates fields,
    synchronously checks diff parseability, commits queued ReviewJob, schedules background worker,
    and returns HTTP 202 {"jobId": "...", "status": "queued"}.
    """
    # 1. Read raw request body bytes exactly once
    body_bytes = await request.body()

    # 2. Raw body payload size enforcement (1 MiB = 1048576 bytes)
    if len(body_bytes) > settings.max_payload_bytes:
        raise PayloadTooLargeError(
            f"Request payload exceeds maximum allowed size of {settings.max_payload_bytes} bytes"
        )

    # 3. JSON Decoding (strictly rejecting NaN / Infinity constants)
    try:
        decoded_body = body_bytes.decode("utf-8")
        data = json.loads(decoded_body, parse_constant=_reject_json_constant)
    except Exception:
        raise InvalidJsonError("Malformed JSON payload")

    # 4. Root JSON Object Check
    if not isinstance(data, dict):
        raise InvalidJsonError("JSON payload must be an object")

    # 5. Extract and Validate 'diff' Field
    if "diff" not in data or data["diff"] is None:
        raise InvalidDiffError("Missing required 'diff' field")

    diff_val = data["diff"]
    if not isinstance(diff_val, str) or not diff_val.strip():
        raise InvalidDiffError("Field 'diff' must be a non-empty string")

    # 6. Extract and Validate 'options' Field
    provider = "mock"
    max_findings = 100

    if "options" not in data:
        options_val = {}
    else:
        options_val = data["options"]
        if not isinstance(options_val, dict):
            raise InvalidDiffError("Field 'options' must be an object")

    if "provider" in options_val:
        prov_val = options_val["provider"]
        if prov_val is None or not isinstance(prov_val, str) or prov_val not in ("mock", "llm"):
            raise InvalidDiffError("Field 'options.provider' must be 'mock' or 'llm'")
        provider = prov_val

    if "maxFindings" in options_val:
        mf_val = options_val["maxFindings"]
        if isinstance(mf_val, bool) or not isinstance(mf_val, int) or mf_val < 0:
            raise InvalidDiffError("Field 'options.maxFindings' must be a non-negative integer")
        max_findings = mf_val

    # 7. Pre-commit parse check & DB queue transaction
    job = await create_queued_job(diff_text=diff_val, provider=provider, max_findings=max_findings)

    # 8. Schedule background worker
    task_manager: BackgroundTaskManager = getattr(request.app.state, "task_manager", None)
    if task_manager is None:
        task_manager = BackgroundTaskManager()
        request.app.state.task_manager = task_manager

    try:
        await submit_job_to_manager(task_manager, job.job_id)
    except Exception:
        raise InternalError("Failed to schedule background review task")


    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "jobId": job.job_id,
            "status": "queued",
        },
    )


@router.get("/{job_id}", status_code=status.HTTP_200_OK)
async def get_review(job_id: str) -> JSONResponse:
    """
    GET /v1/reviews/{jobId} endpoint.
    Retrieves job status and findings/usage if complete. Returns HTTP 404 for unknown job_id.
    """
    job_data = await get_job_by_id(job_id)
    if not job_data:
        raise NotFoundError("Job not found")

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=job_data,
    )
