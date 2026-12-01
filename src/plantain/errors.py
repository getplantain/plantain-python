"""Exception hierarchy for the Plantain SDK."""
from __future__ import annotations

import json
from typing import Any

import httpx


class PlantainError(Exception):
    """Base error raised by the Plantain SDK."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
        detail: Any = None,
        job: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.detail = detail
        self.job = job


class AuthenticationError(PlantainError):
    """Raised on missing or invalid API credentials (HTTP 401)."""


class InsufficientCreditsError(PlantainError):
    """Raised when the account does not have enough credits (HTTP 402)."""


class NotFoundError(PlantainError):
    """Raised when a requested job does not exist (HTTP 404)."""


class ConflictError(PlantainError):
    """Raised when job content is requested before completion (HTTP 409)."""


class GoneError(PlantainError):
    """Raised when job output is no longer available (HTTP 410)."""


class ValidationError(PlantainError):
    """Raised when request parameters are rejected by the API (HTTP 422)."""


class RateLimitError(PlantainError):
    """Raised when rate-limited or capacity is temporarily full (HTTP 429)."""


class JobFailedError(PlantainError):
    """Raised when a generation job finishes with status 'failed'."""


class PlantainTimeoutError(PlantainError):
    """Raised when polling exceeds the configured timeout."""


_STATUS_CLASSES: dict[int, type[PlantainError]] = {
    401: AuthenticationError,
    402: InsufficientCreditsError,
    404: NotFoundError,
    409: ConflictError,
    410: GoneError,
    422: ValidationError,
    429: RateLimitError,
}


def _extract_detail(response: httpx.Response) -> tuple[Any, str]:
    text = response.text
    if not text:
        return None, response.reason_phrase or ""
    try:
        parsed = response.json()
    except ValueError:
        return text, text
    if isinstance(parsed, dict) and "detail" in parsed:
        detail = parsed["detail"]
        if isinstance(detail, str):
            return detail, detail
        return detail, json.dumps(detail)
    return parsed, text


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    return None


def build_http_error(response: httpx.Response) -> PlantainError:
    """Translate an error HTTP response into a specific PlantainError subclass."""
    detail, detail_text = _extract_detail(response)
    retry_after = _parse_retry_after(response.headers.get("retry-after"))
    suffix = f": {detail_text}" if detail_text else ""
    status = response.status_code

    if status == 401:
        message = (
            f"Authentication failed (401){suffix}. "
            "Check PLANTAIN_API_KEY or generate a new key at https://getplantain.com/account."
        )
    elif status == 402:
        message = (
            f"Insufficient credits (402){suffix}. "
            "Top up at https://getplantain.com/account."
        )
    elif status == 429:
        message = f"Rate limited or queue busy (429){suffix}."
    else:
        message = f"Plantain API error ({status}){suffix}"

    exc_cls = _STATUS_CLASSES.get(status, PlantainError)
    return exc_cls(
        message,
        status_code=status,
        retry_after=retry_after,
        detail=detail,
    )
