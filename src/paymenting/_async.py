import asyncio
import functools
from typing import Any, AsyncIterator, Dict, Optional

from ._client import Paymenting


class _AsyncResource:
    """Runs each call of the sync resource in a worker thread, so the event loop never blocks."""

    def __init__(self, resource: Any) -> None:
        self._resource = resource

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._resource, name)
        if not callable(method) or name.startswith("_"):
            return method

        @functools.wraps(method)
        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.to_thread(method, *args, **kwargs)

        return call


class _AsyncPayments(_AsyncResource):
    async def list_all(self, *, status: Optional[str] = None, order_id: Optional[str] = None) -> AsyncIterator[Dict[str, Any]]:
        """Every payment matching the filter, newest first: ``async for payment in pm.payments.list_all(): ...``"""
        page = 1
        while True:
            res = await asyncio.to_thread(self._resource.list, status=status, order_id=order_id, page=page, per_page=100)
            for payment in res["payments"]:
                yield payment
            if page >= int(res["pagination"].get("last_page", 1)) or not res["payments"]:
                return
            page += 1


class AsyncPaymenting:
    """Same API as :class:`Paymenting`, with every call awaitable — for aiogram,
    python-telegram-bot, FastAPI and other asyncio code.

    >>> pm = AsyncPaymenting("pk_...")
    >>> payment = await pm.payments.create(amount=5, currency="USD", order_id=f"tg-{user_id}-{msg_id}")
    """

    def __init__(self, api_key: str = "", **options: Any) -> None:
        self.sync = Paymenting(api_key, **options)
        self.payments = _AsyncPayments(self.sync.payments)
        self.currencies = _AsyncResource(self.sync.currencies)
        self.account = _AsyncResource(self.sync.account)
        self.subscriptions = _AsyncResource(self.sync.subscriptions)
        self.sub_accounts = _AsyncResource(self.sync.sub_accounts)
        self.payouts = _AsyncResource(self.sync.payouts)

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        return await asyncio.to_thread(self.sync.request, method, path, **kwargs)
