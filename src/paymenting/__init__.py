"""Official Python SDK for the Paymenting crypto payment gateway.

    from paymenting import Paymenting
    pm = Paymenting("pk_...")
    payment = pm.payments.create(amount=25, currency="USD", order_id="1001")

Docs: https://account.paymenting.io/docs/api
"""

from . import webhooks
from ._async import AsyncPaymenting
from ._client import DEFAULT_BASE_URL, Paymenting
from ._errors import PaymentingError, SignatureVerificationError
from ._version import __version__

__all__ = [
    "Paymenting",
    "AsyncPaymenting",
    "PaymentingError",
    "SignatureVerificationError",
    "webhooks",
    "DEFAULT_BASE_URL",
    "__version__",
]
