"""
Webhook verification. Venti signs every delivery with the endpoint's secret
and sends the result in the `venti-signature` header:

    venti-signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<body>">

Verify with the body exactly as it arrived (a string or bytes), before any
JSON parsing: parsing and serializing again can change it.

    event = venti.webhooks.construct_event(raw_body, request.headers["venti-signature"], secret)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
from collections.abc import Sequence
from typing import Any, cast

from typing_extensions import TypedDict

from ._errors import VentiPayError, VentiPaySignatureVerificationError

SIGNATURE_HEADER = "venti-signature"
DEFAULT_TOLERANCE_SECONDS = 300

Payload = str | bytes | bytearray | memoryview


class WebhookEvent(TypedDict):
    """What a delivery carries."""

    id: str
    type: str
    """What happened, such as `checkout.paid`."""
    live: bool
    """False for an event of test mode."""
    data: Any
    """The object the event is about, as it was when the event happened."""


def _parse_header(header: str) -> tuple[str | None, list[str]]:
    timestamp: str | None = None
    signatures: list[str] = []
    for part in header.split(","):
        key, _, value = part.partition("=")
        if key.strip() == "t":
            timestamp = value.strip()
        elif key.strip() == "v1":
            signatures.append(value.strip())
    return timestamp, signatures


def _sign(timestamp: str, payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).digest()


def _matches(signature: str, expected: bytes) -> bool:
    try:
        return hmac.compare_digest(bytes.fromhex(signature), expected)
    except ValueError:
        return False


def verify_signature(
    payload: Payload,
    header: str | Sequence[str] | None,
    secret: str,
    *,
    tolerance: float = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> None:
    """
    Raises VentiPaySignatureVerificationError unless `header` is a valid, recent
    signature of `payload` by `secret`.

    - `tolerance`: how old a delivery may be, in seconds. Default 300. Only `0` turns the check off.
    - `now`: the current time in unix seconds, for tests.
    """
    if not isinstance(secret, str) or secret == "":  # pyright: ignore[reportUnnecessaryIsInstance]
        raise VentiPaySignatureVerificationError("A webhook secret is required to verify a signature")
    if not isinstance(payload, (str, bytes, bytearray, memoryview)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise VentiPaySignatureVerificationError(
            "The webhook payload must be the raw request body (a string or bytes), not a parsed object"
        )
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or math.isnan(tolerance) or tolerance < 0:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise VentiPayError("tolerance must be a number of seconds, 0 or more (0 turns the check off)")
    value = header if isinstance(header, str) or header is None else next(iter(header), None)
    if not isinstance(value, str) or value == "":
        raise VentiPaySignatureVerificationError(f"The {SIGNATURE_HEADER} header is missing")
    timestamp, signatures = _parse_header(value)
    if timestamp is None or not (timestamp.isascii() and timestamp.isdigit()) or not signatures:
        raise VentiPaySignatureVerificationError(f"The {SIGNATURE_HEADER} header is malformed")

    # Text that is not valid Unicode cannot be what was signed: it is compared and refused like any other.
    body = payload.encode("utf-8", "surrogatepass") if isinstance(payload, str) else bytes(payload)
    expected = _sign(timestamp, body, secret)
    if not any(_matches(signature, expected) for signature in signatures):
        raise VentiPaySignatureVerificationError(
            "The webhook signature does not match the payload: check the secret, and that the body is the raw one"
        )

    current = time.time() if now is None else now
    if tolerance > 0 and abs(current - int(timestamp)) > tolerance:
        raise VentiPaySignatureVerificationError("The webhook is older than the tolerance allows")


def construct_event(
    payload: Payload,
    header: str | Sequence[str] | None,
    secret: str,
    *,
    tolerance: float = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> WebhookEvent:
    """Verifies a delivery and returns its event."""
    verify_signature(payload, header, secret, tolerance=tolerance, now=now)
    return cast(WebhookEvent, json.loads(payload if isinstance(payload, str) else bytes(payload)))


def generate_test_header(payload: str | bytes, secret: str, timestamp: int | None = None) -> str:
    """A signature header for `payload`, to test your own endpoint."""
    at = str(int(time.time()) if timestamp is None else timestamp)
    body = payload.encode() if isinstance(payload, str) else payload
    return f"t={at},v1={_sign(at, body, secret).hex()}"
