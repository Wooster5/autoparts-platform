import hashlib
import hmac
import json

from services.common import Problem, uid


DEMO_SECRET = b"partsflow-local-demo"


def signature(raw: bytes) -> str:
    return hmac.new(DEMO_SECRET, raw, hashlib.sha256).hexdigest()


class MockBank:
    def __init__(self):
        self.sessions = {}
        self.refunds = {}

    def create_session(self, amount):
        payment_id = uid()
        self.sessions[payment_id] = float(amount)
        return payment_id

    def refund(self, payment_id, reason):
        self.refunds.setdefault(payment_id, reason)

    def webhook(self, payment_id, status):
        if payment_id not in self.sessions:
            raise Problem(404, "Платёжная сессия не найдена")
        body = json.dumps(dict(transactionId=f"demo-{payment_id}", externalPaymentId=payment_id,
                               status=status, amount=self.sessions[payment_id])).encode("utf-8")
        return body, signature(body)
