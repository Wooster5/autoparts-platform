import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import Header

from .common import Idempotency, Problem, app_for, now, uid
from .models import CreateOrder, UpdateStatus


class Order:
    def __init__(self, broker, client, ttl):
        self.broker = broker
        self.client = client
        self.ttl = ttl
        self.orders = {}
        self.keys = Idempotency()
        self.lock = asyncio.Lock()
        broker.subscribe("payment-events", "payment.succeeded", self.payment_received)
        broker.subscribe("payment-events", "payment.failed", self.payment_received)
        self.app = app_for("order-service")
        self.app.post("/api/v1/orders", status_code=201)(self.create)
        self.app.get("/api/v1/orders/{id}")(self.get)
        self.app.patch("/internal/v1/orders/{id}/status")(self.update_status)

    async def create(self, body: CreateOrder,
                     key: Annotated[UUID, Header(alias="Idempotency-Key")]):
        async with self.lock:
            cached = self.keys.get(key, body)
            if cached is not None:
                return cached
            return await self.checkout(body, key)

    async def checkout(self, body, key):
        order_id = uid()
        items = []
        subtotal = Decimal(0)
        for item in body.items:
            path = f"/internal/v1/products/{item.productId}"
            try:
                product = await self.client.call("catalog", "GET", path)
            except Problem as error:
                if error.status == 404:
                    raise Problem(400, "Товар не найден") from error
                raise
            if not product["isActive"]:
                raise Problem(409, "Товар недоступен", "out-of-stock")
            card = await self.client.call("catalog", "GET", f"/api/v1/products/{item.productId}")
            subtotal += Decimal(str(product["price"])) * item.quantity
            items.append(dict(productId=str(item.productId), quantity=item.quantity,
                              title=card["title"], unitPrice=product["price"]))
        address = dict(deliveryAddress=body.deliveryAddress, deliverySlotId=str(body.deliverySlotId))
        quote = await self.client.call("delivery", "POST", "/internal/v1/shipments/quote",
                                       json=dict(address=address["deliveryAddress"],
                                                 slotId=address["deliverySlotId"]))
        total = subtotal + Decimal(str(quote["cost"]))
        lines = [item.model_dump(mode="json") for item in body.items]
        headers = {"Idempotency-Key": order_id}
        hold = await self.client.call("inventory", "POST", "/internal/v1/reservations",
                                      json=dict(orderId=order_id, ttlSeconds=self.ttl, items=lines),
                                      headers=headers)
        reservation_id = hold["reservationId"]
        try:
            payment = await self.client.call("payment", "POST", "/internal/v1/payments",
                                             json=dict(orderId=order_id, amount=float(total), currency="RUB"),
                                             headers=headers)
        except Exception:
            self.broker.publish("order-events", "order.cancelled",
                                dict(orderId=order_id, reservationId=reservation_id,
                                     reason="PAYMENT_INIT_FAILED"))
            raise
        response = dict(orderId=order_id, status="PENDING_PAYMENT", totalAmount=float(total),
                        currency="RUB", paymentUrl=payment["paymentUrl"], items=items,
                        expiresAt=hold["expiresAt"], createdAt=now().isoformat())
        self.orders[order_id] = dict(response=response, paymentId=payment["paymentId"],
                                     reservationId=reservation_id, lines=lines, **address)
        self.keys.save(key, body, response)
        return response.copy()

    def find(self, id):
        record = self.orders.get(str(id))
        if record is None:
            raise Problem(404, "Заказ не найден")
        return record

    def expire(self, record):
        response = record["response"]
        deadline = datetime.fromisoformat(response["expiresAt"])
        if response["status"] == "PENDING_PAYMENT" and now() >= deadline:
            self.transition(record, "CANCELLED", "RESERVATION_EXPIRED")

    async def get(self, id: UUID):
        async with self.lock:
            record = self.find(id)
            self.expire(record)
            return record["response"].copy()

    async def update_status(self, id: UUID, body: UpdateStatus):
        async with self.lock:
            record = self.find(id)
            self.expire(record)
            self.transition(record, body.status, body.reason or "INTERNAL_STATUS_UPDATE")
            return record["response"].copy()

    def transition(self, record, status, reason=None):
        response = record["response"]
        current = response["status"]
        if current == status:
            return
        allowed = {"PENDING_PAYMENT": {"PAID", "CANCELLED"}, "PAID": {"COMPLETED"}}
        if status not in allowed.get(current, set()):
            raise Problem(409, f"Недопустимый переход {current} → {status}")
        response["status"] = status
        payload = dict(orderId=response["orderId"], reservationId=record["reservationId"])
        if status == "CANCELLED":
            self.broker.publish("order-events", "order.cancelled", dict(payload, reason=reason))
        elif status == "PAID":
            self.broker.publish("order-events", "order.paid",
                                dict(payload, deliveryAddress=record["deliveryAddress"],
                                     deliverySlotId=record["deliverySlotId"], items=record["lines"]))

    async def payment_received(self, payload):
        async with self.lock:
            record = self.find(payload["orderId"])
            if record["paymentId"] != payload["paymentId"]:
                raise Problem(409, "Платёж не относится к заказу")
            self.expire(record)
            current = record["response"]["status"]
            if "reason" in payload:
                if current == "PENDING_PAYMENT":
                    self.transition(record, "CANCELLED", payload["reason"])
            elif current == "PENDING_PAYMENT":
                self.transition(record, "PAID")
            elif current == "CANCELLED":
                await self.client.call("payment", "POST",
                                       f"/internal/v1/payments/{payload['paymentId']}/refund",
                                       json=dict(reason="Оплата отменённого заказа"))

    async def expire_pending(self):
        while True:
            async with self.lock:
                for record in self.orders.values():
                    self.expire(record)
            await asyncio.sleep(0.25)
