"""Webhooks from Paymenting.

The gateway POSTs JSON and signs the exact body bytes::

    X-Gateway-Signature: hex(HMAC-SHA256(raw body, secret key sk_...))
    X-Gateway-Event:     payment.completed | payment.repeat | payment.late | payment.late_refunded | subscription.*
    X-Gateway-Resend:    1 when re-sent by hand from the panel

Always verify the raw body bytes (``request.body`` in Django, ``await request.body()`` in
FastAPI, ``request.get_data()`` in Flask), never a re-serialised dict.
"""

import hashlib
import hmac
import json
import re
from typing import Any, Dict, Mapping, Optional, Union

from ._errors import SignatureVerificationError

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

Body = Union[bytes, bytearray, memoryview, str]


def _as_bytes(raw_body: Body) -> bytes:
    if isinstance(raw_body, str):
        return raw_body.encode("utf-8")
    return bytes(raw_body)


def verify(raw_body: Body, signature: Optional[str], secret: str) -> bool:
    """Whether ``signature`` (the X-Gateway-Signature header) matches the body."""
    sig = (signature or "").strip().lower()
    key = (secret or "").strip()
    body = _as_bytes(raw_body) if raw_body is not None else b""

    if not body or not key or not _HEX64.match(sig):
        return False

    expected = hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def construct_event(
    raw_body: Body,
    signature: Optional[str],
    secret: str,
    event_header: Optional[str] = None,
) -> Dict[str, Any]:
    """Verifies the signature and returns the event as a dict.

    Raises :class:`SignatureVerificationError` when it does not match. The event name comes
    from the body, or from the X-Gateway-Event header when the body has none.
    """
    if not verify(raw_body, signature, secret):
        raise SignatureVerificationError()

    try:
        data = json.loads(_as_bytes(raw_body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise SignatureVerificationError("The webhook body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise SignatureVerificationError("The webhook body is not a JSON object.")

    if not data.get("event") and event_header:
        data["event"] = event_header
    return data


def construct_event_from_headers(raw_body: Body, headers: Mapping[str, str], secret: str) -> Dict[str, Any]:
    """Same as :func:`construct_event`, reading the signature and event from a headers mapping
    (any case: ``request.headers`` in Flask, FastAPI, aiohttp or Django)."""
    lower = {str(k).lower(): v for k, v in headers.items()}
    return construct_event(raw_body, lower.get("x-gateway-signature"), secret, lower.get("x-gateway-event"))


def is_api_payment(event: Mapping[str, Any]) -> bool:
    """Payments from payment links, donation pages and POS terminals are not store orders:
    True only for payments created through the API."""
    return event.get("source") in (None, "api")
