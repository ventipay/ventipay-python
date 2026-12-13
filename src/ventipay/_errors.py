"""
Every failure the library reports is a VentiPayError.

The API answers an error as `{ "error": { type, code, message, detail, messages } }`.
`type` says what kind of failure it is and picks the class; `code` says which
one exactly and is what to branch on; `message` is the API's own sentence
for it, in Spanish.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._json import as_dict

DEFAULT_MESSAGE = "An error occurred while communicating with the Venti API"


class VentiPayError(Exception):
    message: str
    type: str | None
    """The API's error type (`invalid_request_error`, `charge_error`, ...)."""
    code: str | None
    """The API's error code (`checkout_already_paid`, `insufficient_funds`, ...)."""
    detail: str | None
    """An optional complement to the code, such as which field is invalid."""
    messages: Any
    """Per-field messages of a validation error."""
    status: int | None
    """HTTP status of the response, when there was one."""
    request_id: str | None
    """`X-Request-Id` of the response: quote it when asking Venti about a failure."""
    headers: Mapping[str, str]

    def __init__(
        self,
        message: str | None = None,
        *,
        type: str | None = None,
        code: str | None = None,
        detail: str | None = None,
        messages: Any = None,
        status: int | None = None,
        request_id: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.message = message or DEFAULT_MESSAGE
        super().__init__(self.message)
        self.type = type
        self.code = code
        self.detail = detail
        self.messages = messages
        self.status = status
        self.request_id = request_id
        self.headers = headers or {}


# The class names are the ones the Node.js library uses, so the two read alike.


class VentiPayAuthError(VentiPayError):
    """The API key is missing, wrong, expired or lacks the scope (401, 403)."""


class VentiPayInvalidError(VentiPayError):
    """The request is not valid: a bad parameter, or a state that does not allow it (400)."""


class VentiPayNotFoundError(VentiPayInvalidError):
    """The object does not exist, or is not yours to see (404)."""


class VentiPayRequestError(VentiPayError):
    """The request was valid but could not be carried out (402)."""


class VentiPayChargeError(VentiPayError):
    """A charge was declined (402). `code` carries the decline reason."""


class VentiPayIdempotencyError(VentiPayError):
    """The idempotency key is in use by a request that has not answered (409)."""


class VentiPayRateLimitError(VentiPayError):
    """Too many requests in too little time (429)."""


class VentiPayUnknownError(VentiPayError):
    """Something failed on Venti's side (5xx), or the answer was not one the library knows."""


class VentiPayConnectionError(VentiPayError):
    """No response arrived: the network failed."""


class VentiPayTimeoutError(VentiPayConnectionError):
    """No response arrived in time."""


class VentiPaySignatureVerificationError(VentiPayError):
    """A webhook's signature did not match its payload."""


_BY_TYPE: dict[str, type[VentiPayError]] = {
    "api_error": VentiPayUnknownError,
    "authentication_error": VentiPayAuthError,
    "charge_error": VentiPayChargeError,
    "idempotency_error": VentiPayIdempotencyError,
    "invalid_request_error": VentiPayInvalidError,
    "rate_limit_error": VentiPayRateLimitError,
    "request_error": VentiPayRequestError,
}


def _by_status(status: int) -> type[VentiPayError]:
    if status in (401, 403):
        return VentiPayAuthError
    if status == 409:
        return VentiPayIdempotencyError
    if status == 429:
        return VentiPayRateLimitError
    if status == 404:
        return VentiPayNotFoundError
    if 400 <= status < 500:
        return VentiPayInvalidError
    return VentiPayUnknownError


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def error_from_response(status: int, body: object, headers: Mapping[str, str]) -> VentiPayError:
    """
    The error for a response that was not a success. A body that is not the
    API's error shape (a proxy's HTML page) still gives a typed error, by status.
    """
    error = as_dict((as_dict(body) or {}).get("error")) or {}
    error_type = _text(error.get("type"))
    code = _text(error.get("code"))

    error_class = _BY_TYPE.get(error_type) if error_type is not None else None
    if error_type == "invalid_request_error" and code == "not_found":
        error_class = VentiPayNotFoundError
    return (error_class or _by_status(status))(
        _text(error.get("message")),
        type=error_type,
        code=code,
        detail=_text(error.get("detail")),
        messages=error.get("messages"),
        status=status,
        request_id=headers.get("x-request-id"),
        headers=headers,
    )
