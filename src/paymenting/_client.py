import json
import platform
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any, Dict, Iterator, List, Optional

from ._errors import PaymentingError
from ._version import __version__

DEFAULT_BASE_URL = "https://account.paymenting.io"

#: Waits longer than this (seconds) are not done automatically; the error is raised instead.
_MAX_RETRY_WAIT = 30


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _clean(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {k: v for k, v in (params or {}).items() if v is not None and v != ""}


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


class Paymenting:
    """Paymenting API client.

    >>> pm = Paymenting("pk_...")
    >>> payment = pm.payments.create(amount=25, currency="USD", order_id="1001")
    >>> payment["payment_url"]  # send the customer here

    For asyncio code (aiogram, python-telegram-bot, FastAPI) use :class:`AsyncPaymenting`.
    """

    def __init__(
        self,
        api_key: str = "",
        *,
        payout_secret: str = "",
        base_url: Optional[str] = None,
        timeout: float = 30,
        max_retries: int = 2,
        app_info: Optional[str] = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._payout_secret = (payout_secret or "").strip()
        self._base_url = ((base_url or "").strip() or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout
        self._max_retries = max(0, int(max_retries))
        self._user_agent = f"paymenting-python/{__version__} python/{platform.python_version()}" + (
            f" {app_info}" if app_info else ""
        )
        self._opener = urllib.request.build_opener(_NoRedirect)

        self.payments = Payments(self)
        self.currencies = Currencies(self)
        self.account = Account(self)
        self.subscriptions = Subscriptions(self)
        self.sub_accounts = SubAccounts(self)
        self.payouts = Payouts(self)

    # -- low level ---------------------------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        auth: bool = True,
        payout: bool = False,
    ) -> Any:
        """Calls the API and returns ``data`` from the response, or raises PaymentingError."""
        if auth and not self._api_key:
            raise PaymentingError("NO_KEY", "The API key is not set.")
        if payout and not self._payout_secret:
            raise PaymentingError("NO_PAYOUT_SECRET", "The payout secret is not set (payout_secret=...).")

        url = self._base_url + "/api/v1" + path
        q = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in _clean(query).items()}
        if q:
            url += "?" + urllib.parse.urlencode(q)

        headers = {"Accept": "application/json", "User-Agent": self._user_agent}
        if auth:
            headers["X-API-Key"] = self._api_key
        if payout:
            headers["X-Payout-Secret"] = self._payout_secret

        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(_clean(body), default=_json_default, ensure_ascii=False).encode("utf-8")

        # Reads can always be repeated; writes only when the gateway turned them away before doing anything (429).
        safe = method in ("GET", "DELETE")

        attempt = 0
        while True:
            try:
                return self._send(method, url, headers, data)
            except PaymentingError as e:
                retryable = e.code == "RATE_LIMITED" or (
                    safe and (e.code in ("NETWORK", "TIMEOUT") or e.status in (502, 503, 504))
                )
                wait = e.retry_after if e.retry_after is not None else min(8.0, 0.5 * 2**attempt) * random.uniform(0.75, 1.25)
                if not retryable or attempt >= self._max_retries or wait > _MAX_RETRY_WAIT or e.code == "MAINTENANCE":
                    raise
                time.sleep(wait)
                attempt += 1

    def _send(self, method: str, url: str, headers: Dict[str, str], data: Optional[bytes]) -> Any:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self._timeout) as res:
                status, raw, res_headers = res.status, res.read(), res.headers
        except urllib.error.HTTPError as e:
            with e:
                status, raw, res_headers = e.code, e.read(), e.headers
        except (socket.timeout, TimeoutError):
            raise PaymentingError("TIMEOUT", f"No answer from Paymenting within {self._timeout} s.") from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise PaymentingError("TIMEOUT", f"No answer from Paymenting within {self._timeout} s.") from None
            raise PaymentingError("NETWORK", f"Could not reach Paymenting: {e.reason}") from None
        except OSError as e:
            raise PaymentingError("NETWORK", f"Could not reach Paymenting: {e}") from None

        retry_header = (res_headers.get("Retry-After") or "").strip() if res_headers else ""
        retry_after = int(retry_header) if retry_header.isdigit() else None

        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise PaymentingError(
                "BAD_RESPONSE", f"Unreadable response from Paymenting (HTTP {status}).", status, retry_after=retry_after
            ) from None
        if not isinstance(parsed, dict):
            raise PaymentingError("BAD_RESPONSE", f"Unexpected response from Paymenting (HTTP {status}).", status)

        if status >= 400 or not parsed.get("success"):
            err = parsed.get("error") or {}
            code = err.get("code") or ("RATE_LIMITED" if status == 429 else "ERROR")
            message = err.get("message") or f"Paymenting returned HTTP {status}."
            validation = parsed.get("validation") if isinstance(parsed.get("validation"), dict) else {}
            if validation:
                details = " | ".join(
                    f"{field}: {' '.join(m if isinstance(m, list) else [str(m)])}" for field, m in validation.items()
                )
                message += f" ({details})"
            until = (parsed.get("maintenance") or {}).get("until") if isinstance(parsed.get("maintenance"), dict) else None
            if code == "MAINTENANCE" and until:
                message += f" (until {until})"
            raise PaymentingError(code, message, status, validation, retry_after, parsed)

        return parsed.get("data")


def _id(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


class _Resource:
    def __init__(self, client: Paymenting) -> None:
        self._client = client


class Payments(_Resource):
    """Invoices: create one, send the customer to its ``payment_url``, follow its status."""

    def create(
        self,
        *,
        amount: Any,
        currency: str,
        crypto: Optional[str] = None,
        order_id: Optional[str] = None,
        customer_email: Optional[str] = None,
        customer_name: Optional[str] = None,
        description: Optional[str] = None,
        callback_url: Optional[str] = None,
        redirect_url: Optional[str] = None,
        expires_in: Optional[int] = None,
        sub_account_id: Optional[str] = None,
        lang: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Creates a payment and returns it (uuid, status, payment_url, expires_at, ...).

        Repeating the call with the same open order_id, amount and currency returns the same payment.
        """
        body = {k: v for k, v in locals().items() if k != "self"}
        try:
            return self._client.request("POST", "/payments", body=body)
        except PaymentingError as e:
            # The requested page language can be switched off on the gateway: fall back to the default one.
            if lang and e.code == "VALIDATION_ERROR" and "lang" in e.validation:
                body.pop("lang")
                return self._client.request("POST", "/payments", body=body)
            raise

    def get(self, uuid: str) -> Dict[str, Any]:
        return self._client.request("GET", f"/payments/{_id(uuid)}")

    def status(self, uuid: str) -> Dict[str, Any]:
        """Lighter call for polling: uuid, status, amounts, confirmations."""
        return self._client.request("GET", f"/payments/{_id(uuid)}/status")

    def list(
        self,
        *,
        status: Optional[str] = None,
        order_id: Optional[str] = None,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """One page: ``{"payments": [...], "pagination": {...}}``."""
        return self._client.request(
            "GET", "/payments", query={"status": status, "order_id": order_id, "page": page, "per_page": per_page}
        )

    def list_all(self, *, status: Optional[str] = None, order_id: Optional[str] = None) -> Iterator[Dict[str, Any]]:
        """Every payment matching the filter, newest first, fetching pages as needed."""
        page = 1
        while True:
            res = self.list(status=status, order_id=order_id, page=page, per_page=100)
            yield from res["payments"]
            if page >= int(res["pagination"].get("last_page", 1)) or not res["payments"]:
                return
            page += 1


class Currencies(_Resource):
    def list(self) -> List[Dict[str, Any]]:
        """Cryptocurrencies the gateway accepts, with minimums and fees. No key needed."""
        return self._client.request("GET", "/currencies", auth=False)

    def fiat(self) -> List[Dict[str, Any]]:
        """Store currencies an invoice can be priced in. No key needed."""
        return self._client.request("GET", "/fiat-currencies", auth=False)

    def rate(self, *, amount: Any, from_currency: str, crypto_symbol: str) -> Dict[str, Any]:
        """How much crypto a store-currency amount is right now."""
        return self._client.request(
            "POST", "/rates", body={"amount": amount, "from_currency": from_currency, "crypto_symbol": crypto_symbol}
        )

    def min_amount(self, *, currency: str, fiat: Optional[str] = None) -> Dict[str, Any]:
        """Smallest payment the gateway accepts for a cryptocurrency, fees included."""
        return self._client.request("GET", "/min-amount", query={"currency": currency, "fiat": fiat})


class Account(_Resource):
    def ping(self) -> Dict[str, Any]:
        """Checks the API key; returns the site it belongs to."""
        return self._client.request("GET", "/ping")

    def balance(self) -> Any:
        """Your balance per cryptocurrency."""
        return self._client.request("GET", "/balance")

    def status(self) -> Dict[str, Any]:
        """Public gateway status. No key needed."""
        return self._client.request("GET", "/status", auth=False)


class Subscriptions(_Resource):
    """Recurring billing: the subscriber pays each period's invoice (``invoice_url``)."""

    def plans(self) -> List[Dict[str, Any]]:
        return self._client.request("GET", "/subscription-plans")

    def list(self, *, page: Optional[int] = None, per_page: Optional[int] = None) -> Dict[str, Any]:
        """``{"items": [...], "page": n, "total": n}``"""
        return self._client.request("GET", "/subscriptions", query={"page": page, "per_page": per_page})

    def create(
        self, *, plan_id: str, email: str, name: Optional[str] = None, external_id: Optional[str] = None
    ) -> Dict[str, Any]:
        return self._client.request(
            "POST", "/subscriptions", body={"plan_id": plan_id, "email": email, "name": name, "external_id": external_id}
        )

    def get(self, subscription_id: Any) -> Dict[str, Any]:
        return self._client.request("GET", f"/subscriptions/{_id(subscription_id)}")

    def cancel(self, subscription_id: Any) -> Dict[str, Any]:
        return self._client.request("DELETE", f"/subscriptions/{_id(subscription_id)}")


class SubAccounts(_Resource):
    """Separate balances for the users of your platform (or your bot)."""

    def list(self, *, page: Optional[int] = None, per_page: Optional[int] = None) -> Dict[str, Any]:
        return self._client.request("GET", "/sub-accounts", query={"page": page, "per_page": per_page})

    def create(self, *, name: Optional[str] = None, external_id: Optional[str] = None) -> Dict[str, Any]:
        """``external_id``: your own user id (e.g. a Telegram user id), unique per account."""
        return self._client.request("POST", "/sub-accounts", body={"name": name, "external_id": external_id})

    def get(self, sub_account_id: str, *, history: Optional[int] = None) -> Dict[str, Any]:
        """``history``: how many latest balance movements to include (1-200, default 20)."""
        return self._client.request("GET", f"/sub-accounts/{_id(sub_account_id)}", query={"history": history})

    def update(self, sub_account_id: str, *, name: Optional[str] = None, is_active: Optional[bool] = None) -> Dict[str, Any]:
        return self._client.request("PATCH", f"/sub-accounts/{_id(sub_account_id)}", body={"name": name, "is_active": is_active})

    def transfer(self, *, currency: str, amount: Any, from_: str, to: str) -> Dict[str, Any]:
        """Moves balance between sub-accounts, or between one and your own balance (``"master"``)."""
        return self._client.request(
            "POST", "/sub-accounts/transfers", body={"currency": currency, "amount": amount, "from": from_, "to": to}
        )


class Payouts(_Resource):
    """Sending crypto out. Needs ``payout_secret`` and a server IP on the payout allowlist."""

    def list(self, *, page: Optional[int] = None, per_page: Optional[int] = None) -> Dict[str, Any]:
        return self._client.request("GET", "/payouts", query={"page": page, "per_page": per_page}, payout=True)

    def create(self, *, withdrawals: List[Dict[str, Any]], fee_payer: Optional[str] = None) -> Dict[str, Any]:
        """Sends to one or more addresses: ``withdrawals=[{"currency", "address", "amount", "external_id"?}]``.

        When the result's status is ``"awaiting_verification"``, a code was emailed to the account
        owner: pass it to :meth:`verify` before ``verify_until``.
        """
        return self._client.request("POST", "/payouts", body={"withdrawals": withdrawals, "fee_payer": fee_payer}, payout=True)

    def get(self, payout_id: str) -> Dict[str, Any]:
        return self._client.request("GET", f"/payouts/{_id(payout_id)}", payout=True)

    def verify(self, payout_id: str, code: str) -> Dict[str, Any]:
        return self._client.request("POST", f"/payouts/{_id(payout_id)}/verify", body={"code": code}, payout=True)

    def cancel(self, payout_id: str) -> Dict[str, Any]:
        """Cancels a payout that has not been sent yet."""
        return self._client.request("DELETE", f"/payouts/{_id(payout_id)}", payout=True)
