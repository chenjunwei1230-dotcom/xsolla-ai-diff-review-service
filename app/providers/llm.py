import json
from typing import Optional
import httpx

from app.config import settings
from app.providers.base import BaseProvider
from app.providers.models import Finding
from app.services.diff_parser import ParsedDiff

VALID_SEVERITIES = {"critical", "high", "medium", "low"}
VALID_CATEGORIES = {"security", "correctness", "performance", "style"}


class LLMProviderError(Exception):
    """Base exception for LLM provider failures with sanitized message."""
    def __init__(self, message: str):
        super().__init__(message)
        self.sanitized_message = message


class LLMConfigurationError(LLMProviderError):
    def __init__(self, message: str = "LLM provider is not configured"):
        super().__init__(message)


class LLMAuthenticationError(LLMProviderError):
    def __init__(self, message: str = "LLM provider authentication failed"):
        super().__init__(message)


class LLMTimeoutError(LLMProviderError):
    def __init__(self, message: str = "LLM provider request timed out"):
        super().__init__(message)


class LLMConnectionError(LLMProviderError):
    def __init__(self, message: str = "LLM provider service unreachable"):
        super().__init__(message)


class LLMRateLimitError(LLMProviderError):
    def __init__(self, message: str = "LLM provider rate limit exceeded"):
        super().__init__(message)


class LLMResponseError(LLMProviderError):
    def __init__(self, message: str = "LLM provider returned malformed response"):
        super().__init__(message)


class LLMUnexpectedError(LLMProviderError):
    def __init__(self, message: str = "LLM provider encountered an error"):
        super().__init__(message)


class LLMProvider(BaseProvider):
    def __init__(self, transport: Optional[httpx.BaseTransport] = None):
        self.transport = transport

    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        api_key = settings.llm_api_key
        model = settings.llm_model

        if not api_key or not model:
            raise LLMConfigurationError() from None

        base_url = settings.llm_base_url.rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        diff_content = "".join(f.raw_text for f in diff.files)

        payload = {
            "model": model,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an AI code reviewer analyzing a unified diff chunk. "
                        "Review added lines ('+') only. Output ONLY a valid JSON object matching this schema:\n"
                        '{\n  "findings": [\n    {\n'
                        '      "ruleId": "LLM-001",\n'
                        '      "path": "file/path.py",\n'
                        '      "line": 42,\n'
                        '      "severity": "critical" | "high" | "medium" | "low",\n'
                        '      "category": "security" | "correctness" | "performance" | "style",\n'
                        '      "title": "Short summary",\n'
                        '      "evidence": "added line text"\n'
                        '    }\n  ]\n}\n'
                        "Return empty findings list if no issues found."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Analyze the following unified diff chunk:\n\n{diff_content}",
                },
            ],
        }

        timeout = httpx.Timeout(settings.llm_timeout_seconds)

        try:
            with httpx.Client(timeout=timeout, transport=self.transport) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException:
            raise LLMTimeoutError() from None
        except (httpx.NetworkError, httpx.ConnectError, httpx.RequestError):
            raise LLMConnectionError() from None
        except Exception as exc:
            if isinstance(exc, LLMProviderError):
                raise
            raise LLMUnexpectedError() from None

        if response.status_code in (401, 403):
            raise LLMAuthenticationError() from None
        elif response.status_code == 429:
            raise LLMRateLimitError() from None
        elif response.status_code >= 500:
            raise LLMUnexpectedError() from None
        elif response.status_code != 200:
            raise LLMUnexpectedError() from None

        try:
            res_json = response.json()
        except Exception:
            raise LLMResponseError() from None

        if not isinstance(res_json, dict) or "choices" not in res_json:
            raise LLMResponseError() from None

        choices = res_json.get("choices")
        if not isinstance(choices, list) or len(choices) == 0:
            raise LLMResponseError() from None

        first_choice = choices[0]
        if not isinstance(first_choice, dict) or "message" not in first_choice:
            raise LLMResponseError() from None

        message = first_choice.get("message")
        if not isinstance(message, dict) or "content" not in message:
            raise LLMResponseError() from None

        raw_content = message.get("content")
        if not isinstance(raw_content, str) or not raw_content.strip():
            raise LLMResponseError() from None

        text = raw_content.strip()

        # Extract JSON from markdown fence if formatted as code block
        if text.startswith("```"):
            lines = text.splitlines()
            if lines[0].strip() != "```json" or lines[-1].strip() != "```":
                raise LLMResponseError() from None
            fence_lines = [l for l in lines if l.strip().startswith("```")]
            if len(fence_lines) != 2:
                raise LLMResponseError() from None
            text = "\n".join(lines[1:-1]).strip()

        if not text.startswith("{") or not text.endswith("}"):
            raise LLMResponseError() from None

        try:
            parsed_body = json.loads(text)
        except Exception:
            raise LLMResponseError() from None

        if not isinstance(parsed_body, dict):
            raise LLMResponseError() from None

        if "findings" not in parsed_body or not isinstance(parsed_body["findings"], list):
            raise LLMResponseError() from None

        findings_list = parsed_body["findings"]
        result_findings: list[Finding] = []

        for item in findings_list:
            if not isinstance(item, dict):
                raise LLMResponseError() from None

            rule_id = item.get("ruleId")
            path = item.get("path")
            line = item.get("line")
            severity = item.get("severity")
            category = item.get("category")
            title = item.get("title")
            evidence = item.get("evidence")

            if not isinstance(rule_id, str) or not rule_id.strip():
                raise LLMResponseError() from None
            if not isinstance(path, str) or not path.strip():
                raise LLMResponseError() from None
            if isinstance(line, bool) or not isinstance(line, int) or line <= 0:
                raise LLMResponseError() from None
            if severity not in VALID_SEVERITIES:
                raise LLMResponseError() from None
            if category not in VALID_CATEGORIES:
                raise LLMResponseError() from None
            if not isinstance(title, str) or not title.strip():
                raise LLMResponseError() from None
            if not isinstance(evidence, str):
                raise LLMResponseError() from None

            finding_id = f"{rule_id}:{path}:{line}"

            result_findings.append(
                Finding(
                    id=finding_id,
                    ruleId=rule_id,
                    path=path,
                    line=line,
                    severity=severity,  # type: ignore[arg-type]
                    category=category,  # type: ignore[arg-type]
                    title=title,
                    evidence=evidence,
                )
            )

        return result_findings
