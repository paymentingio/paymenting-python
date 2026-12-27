from typing import Any, Dict, List, Optional

_TEMPORARY = {"NETWORK", "TIMEOUT", "MAINTENANCE", "RATE_LIMITED", "TOO_MANY_OPEN_PAYMENTS"}


class PaymentingError(Exception):
    """Error from the Paymenting API, or from reaching it.

    ``code`` is the gateway's error code (AMOUNT_TOO_LOW, VALIDATION_ERROR, RATE_LIMITED,
    MAINTENANCE, ...) or one of the SDK's own: NETWORK, TIMEOUT, BAD_RESPONSE, NO_KEY,
    NO_PAYOUT_SECRET.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 0,
        validation: Optional[Dict[str, List[str]]] = None,
        retry_after: Optional[int] = None,
        body: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        #: HTTP status, 0 when the gateway was not reached.
        self.status = status
        #: Field -> messages, for VALIDATION_ERROR.
        self.validation: Dict[str, List[str]] = validation or {}
        #: Seconds to wait before trying again (429 and 503).
        self.retry_after = retry_after
        #: The whole error body, e.g. ``rows`` for PAYOUT_REJECTED.
        self.body = body

    @property
    def is_temporary(self) -> bool:
        """A temporary problem: the same request may work later."""
        return self.code in _TEMPORARY or self.status >= 500

    def __repr__(self) -> str:
        return f"PaymentingError(code={self.code!r}, status={self.status}, message={self.message!r})"


class SignatureVerificationError(PaymentingError):
    """The webhook signature is missing or does not match. Answer the request with 400 or 401."""

    def __init__(self, message: str = "The webhook signature is not valid.") -> None:
        super().__init__("INVALID_SIGNATURE", message)
