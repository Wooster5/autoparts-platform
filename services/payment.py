import hmac
from typing import Annotated
from uuid import UUID

from fastapi import Header, Request, Response
from pydantic import ValidationError

from mocks.bank import signature
from .common import Idempotency, Problem, app_for
from .models import BankWebhook, CreatePayment, Refund


class Payment:
    def __init__(self, broker, bank, public_url):
        self.broker = broker
        self.bank = bank
        self.public_url = public_url
        self.payments = {}
        self.webhooks = {}
        self.keys = Idempotency()
        self.app = app_for("payment-service")
        self.app.post("/internal/v1/payments", status_code=201)(self.create)
        self.app.post("/api/v1/payments/webhook")(self.webhook)
        self.app.post("/internal/v1/payments/{paymentId}/refund", status_code=202)(self.refund)

    async def create(self, body: CreatePayment,
                     key: Annotated[UUID, Header(alias="Idempotency-Key")]):
        cached = self.keys.get(key, body)
        if cached is not None:
            return cached
        payment_id = self.bank.create_session(body.amount)
        response = dict(paymentId=payment_id, orderId=str(body.orderId), status="PENDING",
                        paymentUrl=f"{self.public_url}/demo/bank/{payment_id}")
        self.payments[payment_id] = dict(response, amount=body.amount, currency=body.currency)
        self.keys.save(key, body, response)
        return response

    def payment(self, payment_id):
        record = self.payments.get(payment_id)
        if record is None:
            raise Problem(404, "Платёж не найден")
        return record

    @staticmethod
    def event_payload(record):
        return dict(paymentId=record["paymentId"], orderId=record["orderId"],
                    amount=float(record["amount"]), currency=record["currency"])

    async def webhook(self, request: Request,
                      signed: Annotated[str, Header(alias="X-Signature-SHA256")]):
        raw = await request.body()
        if not hmac.compare_digest(signature(raw).encode("ascii"), signed.encode("utf-8")):
            raise Problem(401, "Недействительная подпись банка")
        try:
            body = BankWebhook.model_validate_json(raw)
        except ValidationError as error:
            raise Problem(400, "Некорректное тело банковского вебхука") from error
        payment_id = str(body.externalPaymentId)
        record = self.payment(payment_id)
        previous = self.webhooks.get(body.transactionId)
        if previous is not None:
            if previous != body:
                raise Problem(409, "transactionId уже связан с другим уведомлением")
            return Response(status_code=200)
        if body.amount != record["amount"]:
            raise Problem(409, "Сумма вебхука отличается от суммы платежа")
        new_status = "SUCCEEDED" if body.status == "SUCCESS" else "FAILED"
        if record["status"] == "PENDING":
            record["status"] = new_status
            event_type = "payment.succeeded" if new_status == "SUCCEEDED" else "payment.failed"
            payload = self.event_payload(record)
            if new_status == "FAILED":
                payload["reason"] = "PAYMENT_DECLINED"
            self.broker.publish("payment-events", event_type, payload)
        elif record["status"] != new_status and (record["status"], new_status) != ("REFUNDED", "SUCCEEDED"):
            raise Problem(409, "Платёж уже завершён с другим результатом")
        self.webhooks[body.transactionId] = body
        return Response(status_code=200)

    async def refund(self, paymentId: UUID, body: Refund):
        payment_id = str(paymentId)
        record = self.payment(payment_id)
        if record["status"] == "REFUNDED":
            return Response(status_code=202)
        if record["status"] != "SUCCEEDED":
            raise Problem(409, "Возврат возможен после успешного платежа")
        self.bank.refund(payment_id, body.reason)
        record["status"] = "REFUNDED"
        self.broker.publish("payment-events", "payment.refunded",
                            dict(self.event_payload(record), reason=body.reason))
        return Response(status_code=202)
