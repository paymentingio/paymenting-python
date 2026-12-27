# Paymenting Python SDK

Official Python client for the [Paymenting](https://paymenting.io) crypto payment gateway.
Accept USDT, TRX, BTC and other cryptocurrencies, run subscriptions, keep balances for your own
users, send payouts, and verify webhooks, in a few lines.

- Python 3.9+, **no dependencies**
- Sync `Paymenting` and async `AsyncPaymenting` (aiogram, python-telegram-bot, FastAPI)
- Automatic retries for rate limits and temporary network errors (never double-sends a payout)
- Clear errors: `e.code`, `e.status`, `e.validation`

API reference: https://account.paymenting.io/docs/api

## Install

```bash
pip install "git+https://github.com/paymentingio/paymenting-python.git"
```

## Create a payment

```python
import os
from paymenting import Paymenting

pm = Paymenting(os.environ["PAYMENTING_API_KEY"])  # pk_...

payment = pm.payments.create(
    amount=25,
    currency="USD",
    order_id="1001",             # same open order_id + amount returns the same payment
    customer_email="buyer@example.com",
)
print(payment["payment_url"])    # send the customer here
```

## Telegram bot (aiogram 3)

```python
from aiogram import Router, types
from aiogram.filters import Command
from paymenting import AsyncPaymenting

pm = AsyncPaymenting(os.environ["PAYMENTING_API_KEY"])
router = Router()

@router.message(Command("buy"))
async def buy(message: types.Message):
    payment = await pm.payments.create(
        amount=5, currency="USD",
        order_id=f"tg-{message.from_user.id}-{message.message_id}",
        description="Premium, 1 month",
    )
    await message.answer(f"Pay here: {payment['payment_url']}")
```

## Webhooks

When a payment completes, Paymenting POSTs it to your webhook URL, signed with your secret key (`sk_...`).
Verify the **raw** body.

```python
# FastAPI
from fastapi import FastAPI, Request, HTTPException
from paymenting import webhooks, SignatureVerificationError

app = FastAPI()

@app.post("/paymenting/webhook")
async def paymenting_webhook(request: Request):
    try:
        event = webhooks.construct_event_from_headers(
            await request.body(), request.headers, os.environ["PAYMENTING_SECRET_KEY"]
        )
    except SignatureVerificationError:
        raise HTTPException(400, "bad signature")

    if event["event"] == "payment.completed" and webhooks.is_api_payment(event):
        await mark_order_paid(event["order_id"], event["amount_received"], event["tx_hash"])
    return {"ok": True}   # any 2xx; otherwise Paymenting retries 5 times, a minute apart
```

Flask: `webhooks.construct_event_from_headers(request.get_data(), request.headers, secret)`.
Django: `webhooks.construct_event_from_headers(request.body, request.headers, secret)`.

Events: `payment.completed`, `payment.repeat` (another deposit to a finished payment's address),
`payment.late`, `payment.late_refunded`, `subscription.*`. A webhook re-sent by hand from the panel
has `"resent": true`, so handle each payment once.

## Everything else

```python
pm.payments.get(uuid)
pm.payments.status(uuid)                       # light, for polling
pm.payments.list(status="completed", per_page=50)
for p in pm.payments.list_all(status="completed"):   # every page
    ...

pm.currencies.list()                           # accepted cryptocurrencies (no key needed)
pm.currencies.fiat()                           # store currencies
pm.currencies.rate(amount=25, from_currency="USD", crypto_symbol="USDT_TRC20")
pm.currencies.min_amount(currency="USDT_TRC20", fiat="USD")

pm.account.ping()                              # check the key
pm.account.balance()

# Subscriptions
pm.subscriptions.plans()
sub = pm.subscriptions.create(plan_id="pro-monthly", email="user@example.com")
pm.subscriptions.cancel(sub["id"])

# Sub-accounts: a separate balance for each of your users (e.g. each Telegram user)
wallet = pm.sub_accounts.create(external_id=str(telegram_user_id), name="Sara")
pm.payments.create(amount=10, currency="USD", sub_account_id=wallet["id"])
pm.sub_accounts.transfer(currency="USDT_TRC20", amount=5, from_=wallet["id"], to="master")
```

Amounts can be `int`, `float`, `str` or `Decimal`.

### Payouts

Payouts need the separate payout secret and your server's IP on the payout allowlist
(panel → API → Payouts). Keep the secret on the server only.

```python
pm = Paymenting(os.environ["PAYMENTING_API_KEY"], payout_secret=os.environ["PAYMENTING_PAYOUT_SECRET"])

payout = pm.payouts.create(withdrawals=[
    {"currency": "USDT_TRC20", "address": "T...", "amount": 50, "external_id": "w-77"},
])
if payout["status"] == "awaiting_verification":
    # a code was emailed to the account owner
    payout = pm.payouts.verify(payout["id"], code_from_email)
```

## Errors

```python
from paymenting import PaymentingError

try:
    pm.payments.create(amount="0.5", currency="USD")
except PaymentingError as e:
    e.code          # "AMOUNT_TOO_LOW", "VALIDATION_ERROR", "RATE_LIMITED", "MAINTENANCE", "NETWORK", ...
    e.status        # HTTP status, 0 if the gateway was not reached
    e.validation    # {"field": ["message"]}
    e.is_temporary  # True -> try again later
```

## Options

```python
Paymenting(
    "pk_...",
    payout_secret="...",                       # payouts only
    base_url="https://account.paymenting.io",
    timeout=30,                                # seconds per attempt
    max_retries=2,
    app_info="my-bot/1.0",                     # added to the User-Agent
)
```

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

## License

MIT
