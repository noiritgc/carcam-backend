"""Domain exceptions mapped cleanly to Spec Section 10 HTTP status codes."""

from __future__ import annotations


class AppError(Exception):
    """Base application error carrying an HTTP status code and error code."""

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.headers = headers or {}


class BadRequestError(AppError):
    status_code = 400
    error_code = "bad_request"


class UnauthorizedError(AppError):
    status_code = 401
    error_code = "unauthorized"


class NotFoundError(AppError):
    status_code = 404
    error_code = "not_found"


class ConflictError(AppError):
    status_code = 409
    error_code = "conflict"


class PayloadTooLargeError(AppError):
    status_code = 413
    error_code = "payload_too_large"


class UnsupportedMediaTypeError(AppError):
    status_code = 415
    error_code = "unsupported_media_type"


class RateLimitExceededError(AppError):
    status_code = 429
    error_code = "rate_limit_exceeded"
