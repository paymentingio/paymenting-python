import asyncio
import json
import threading
import time
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from paymenting import AsyncPaymenting, Paymenting, PaymentingError, SignatureVerificationError, webhooks

# Fake gateway: each test sets RESPONSES (one per request, the last one repeats) and reads SEEN.
RESPONSES = []
SEEN = []


class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        SEEN.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": json.loads(raw) if raw else None,
            }
        )
        status, body, extra = (RESPONSES[min(len(SEEN), len(RESPONSES)) - 1] + ({},))[:3]
        if extra.get("sleep"):
            time.sleep(extra["sleep"])
        payload = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            for k, v in extra.get("headers", {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    do_GET = do_POST = do_PATCH = do_DELETE = _handle


def ok(data, status=200):
    return (status, {"success": True, "data": data})


def fail(status, code, message="x", **extra_body):
    return (status, {"success": False, "error": {"code": code, "message": message}, **extra_body})


# hash_hmac('sha256', BODY, 'sk_test_secret') made with PHP, the gateway's own formula
BODY = '{"event":"payment.completed","payment_id":"9b1f","order_id":"A1","status":"completed","source":"api"}'
SIG = "95eb23650ef556959a024881f5de0e87a6fae7d8534659b2a42498e974f26061"


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        RESPONSES.clear()
        SEEN.clear()

    def client(self, **options):
        return Paymenting("pk_test", **{"base_url": self.base_url, "max_retries": 2, **options})

    def test_create_payment(self):
        RESPONSES.append(ok({"uuid": "u1", "payment_url": "https://pay/x"}, 201))
        p = self.client(app_info="bot/1").payments.create(amount=Decimal("10.50"), currency="USD", order_id="A1", description=None)
        self.assertEqual(p["uuid"], "u1")
        req = SEEN[0]
        self.assertEqual((req["method"], req["path"]), ("POST", "/api/v1/payments"))
        self.assertEqual(req["headers"]["x-api-key"], "pk_test")
        self.assertRegex(req["headers"]["user-agent"], r"^paymenting-python/1\.0\.0 python/\S+ bot/1$")
        self.assertEqual(req["body"], {"amount": "10.50", "currency": "USD", "order_id": "A1"})

    def test_validation_error(self):
        RESPONSES.append(fail(422, "VALIDATION_ERROR", "The given data was invalid.", validation={"amount": ["The amount field is required."]}))
        with self.assertRaises(PaymentingError) as ctx:
            self.client().payments.create(amount="", currency="USD")
        e = ctx.exception
        self.assertEqual((e.code, e.status), ("VALIDATION_ERROR", 422))
        self.assertEqual(e.validation["amount"], ["The amount field is required."])
        self.assertIn("amount: The amount field is required.", str(e))
        self.assertFalse(e.is_temporary)
        self.assertEqual(len(SEEN), 1)

    def test_language_fallback(self):
        RESPONSES.extend([fail(422, "VALIDATION_ERROR", validation={"lang": ["bad"]}), ok({"uuid": "u2"}, 201)])
        self.assertEqual(self.client().payments.create(amount=5, currency="USD", lang="xx")["uuid"], "u2")
        self.assertNotIn("lang", SEEN[1]["body"])

    def test_rate_limit_retry(self):
        RESPONSES.extend([fail(429, "RATE_LIMITED") + ({"headers": {"Retry-After": "1"}},), ok({"uuid": "u3"}, 201)])
        self.assertEqual(self.client().payments.create(amount=5, currency="USD")["uuid"], "u3")
        self.assertEqual(len(SEEN), 2)

    def test_get_retried_post_not(self):
        RESPONSES.extend([(502, "<html>bad gateway</html>"), ok({"uuid": "g"})])
        self.assertEqual(self.client().payments.get("g")["uuid"], "g")
        self.assertEqual(len(SEEN), 2)

        RESPONSES.clear()
        SEEN.clear()
        RESPONSES.append((502, "<html>bad gateway</html>"))
        with self.assertRaises(PaymentingError) as ctx:
            self.client().payments.create(amount=1, currency="USD")
        self.assertEqual(ctx.exception.code, "BAD_RESPONSE")
        self.assertTrue(ctx.exception.is_temporary)
        self.assertEqual(len(SEEN), 1)

    def test_maintenance(self):
        RESPONSES.append(fail(503, "MAINTENANCE", "Down.", maintenance={"until": "12:00"}) + ({"headers": {"Retry-After": "600"}},))
        with self.assertRaises(PaymentingError) as ctx:
            self.client().account.ping()
        self.assertEqual((ctx.exception.code, ctx.exception.retry_after), ("MAINTENANCE", 600))
        self.assertIn("12:00", str(ctx.exception))
        self.assertEqual(len(SEEN), 1)

    def test_list_all(self):
        for n in (1, 2, 3):
            RESPONSES.append(ok({"payments": [{"uuid": f"p{n}"}], "pagination": {"total": 3, "per_page": 1, "current_page": n, "last_page": 3}}))
        uuids = [p["uuid"] for p in self.client().payments.list_all(status="completed")]
        self.assertEqual(uuids, ["p1", "p2", "p3"])
        q = parse_qs(urlparse(SEEN[0]["path"]).query)
        self.assertEqual((q["status"], q["per_page"], q["page"]), (["completed"], ["100"], ["1"]))

    def test_public_endpoints(self):
        RESPONSES.append(ok([{"symbol": "USDT_TRC20"}]))
        c = Paymenting(base_url=self.base_url)
        self.assertEqual(c.currencies.list()[0]["symbol"], "USDT_TRC20")
        self.assertNotIn("x-api-key", SEEN[0]["headers"])
        with self.assertRaises(PaymentingError) as ctx:
            c.payments.get("x")
        self.assertEqual(ctx.exception.code, "NO_KEY")

    def test_payouts_secret(self):
        with self.assertRaises(PaymentingError) as ctx:
            self.client().payouts.list()
        self.assertEqual(ctx.exception.code, "NO_PAYOUT_SECRET")
        self.assertEqual(len(SEEN), 0)

        RESPONSES.append(ok({"id": "b1", "status": "awaiting_verification"}, 201))
        res = self.client(payout_secret="ps_secret").payouts.create(
            withdrawals=[{"currency": "USDT_TRC20", "address": "T...", "amount": Decimal("5")}]
        )
        self.assertEqual(res["status"], "awaiting_verification")
        self.assertEqual(SEEN[0]["headers"]["x-payout-secret"], "ps_secret")
        self.assertEqual(SEEN[0]["body"], {"withdrawals": [{"currency": "USDT_TRC20", "address": "T...", "amount": "5"}]})

    def test_transfer_uses_from_and_to(self):
        RESPONSES.append(ok({"transfer_id": "t1"}))
        self.client().sub_accounts.transfer(currency="USDT_TRC20", amount=2, from_="master", to="sa_1")
        self.assertEqual(SEEN[0]["body"], {"currency": "USDT_TRC20", "amount": 2, "from": "master", "to": "sa_1"})

    def test_network_error(self):
        c = Paymenting("pk", base_url="http://127.0.0.1:1", max_retries=1)
        with self.assertRaises(PaymentingError) as ctx:
            c.payments.get("x")
        self.assertEqual(ctx.exception.code, "NETWORK")
        self.assertTrue(ctx.exception.is_temporary)

    def test_timeout(self):
        RESPONSES.append(ok({}) + ({"sleep": 2},))
        c = Paymenting("pk", base_url=self.base_url, timeout=0.5, max_retries=0)
        with self.assertRaises(PaymentingError) as ctx:
            c.account.ping()
        self.assertEqual(ctx.exception.code, "TIMEOUT")

    def test_async_client(self):
        RESPONSES.append(ok({"uuid": "a1", "payment_url": "https://pay/a1"}, 201))

        async def main():
            pm = AsyncPaymenting("pk_test", base_url=self.base_url)
            created = await pm.payments.create(amount=5, currency="USD")
            # several bot users at once: calls run side by side
            RESPONSES.clear()
            RESPONSES.append(ok({"uuid": "a1", "status": "awaiting"}))
            statuses = await asyncio.gather(*(pm.payments.status("a1") for _ in range(5)))
            return created, statuses

        created, statuses = asyncio.run(main())
        self.assertEqual(created["uuid"], "a1")
        self.assertEqual([s["status"] for s in statuses], ["awaiting"] * 5)


class WebhookTest(unittest.TestCase):
    def test_verify(self):
        self.assertTrue(webhooks.verify(BODY, SIG, "sk_test_secret"))
        self.assertTrue(webhooks.verify(BODY.encode(), SIG.upper(), "sk_test_secret"))
        self.assertFalse(webhooks.verify(BODY + " ", SIG, "sk_test_secret"))
        self.assertFalse(webhooks.verify(BODY, SIG, "sk_other"))
        self.assertFalse(webhooks.verify(BODY, "abc", "sk_test_secret"))
        self.assertFalse(webhooks.verify(BODY, None, "sk_test_secret"))

    def test_construct_event(self):
        ev = webhooks.construct_event(BODY, SIG, "sk_test_secret")
        self.assertEqual(ev["event"], "payment.completed")
        self.assertTrue(webhooks.is_api_payment(ev))

        ev = webhooks.construct_event_from_headers(BODY.encode(), {"X-Gateway-Signature": SIG, "X-Gateway-Event": "payment.completed"}, "sk_test_secret")
        self.assertEqual(ev["order_id"], "A1")

        with self.assertRaises(SignatureVerificationError):
            webhooks.construct_event(BODY, "f" * 64, "sk_test_secret")


if __name__ == "__main__":
    unittest.main()
