from collections import Counter
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Header, Response

from .catalog import PRODUCT_ID
from .common import Idempotency, Problem, app_for, now, uid
from .models import CreateReservation


def quantities(items):
    result = Counter()
    for item in items:
        result[str(item.productId)] += item.quantity
    return result


class Inventory:
    def __init__(self, broker):
        self.broker = broker
        self.stock = {PRODUCT_ID: 5}
        self.reservations = {}
        self.keys = Idempotency()
        broker.subscribe("order-events", "order.paid", self.deduct)
        broker.subscribe("order-events", "order.cancelled", self.release_cancelled)
        self.app = app_for("inventory-service")
        self.app.post("/internal/v1/reservations", status_code=201)(self.reserve)
        self.app.post("/internal/v1/reservations/{reservationId}/release", status_code=204)(self.release)

    def available(self, product_id):
        reserved = sum(record["quantities"][product_id] for record in self.reservations.values()
                       if record["status"] == "ACTIVE")
        return self.stock.get(product_id, 0) - reserved

    async def reserve(self, body: CreateReservation,
                      key: Annotated[UUID, Header(alias="Idempotency-Key")]):
        cached = self.keys.get(key, body)
        if cached is not None:
            return cached
        requested = quantities(body.items)
        for product_id, quantity in requested.items():
            current = self.available(product_id)
            if quantity > current:
                raise Problem(409, f"Доступно {current} шт., запрошено {quantity} шт.",
                              "out-of-stock")
        reservation_id = uid()
        response = dict(reservationId=reservation_id, orderId=str(body.orderId),
                        status="ACTIVE", expiresAt=(now() + timedelta(seconds=body.ttlSeconds)).isoformat())
        self.reservations[reservation_id] = dict(response, quantities=requested)
        self.keys.save(key, body, response)
        return response

    def release_hold(self, reservation_id):
        record = self.reservations.get(reservation_id)
        if record is None:
            raise Problem(404, "Резерв не найден")
        if record["status"] == "ACTIVE":
            record["status"] = "RELEASED"

    async def release(self, reservationId: UUID):
        self.release_hold(str(reservationId))
        return Response(status_code=204)

    async def release_cancelled(self, payload):
        self.release_hold(payload["reservationId"])

    async def deduct(self, payload):
        record = self.reservations[payload["reservationId"]]
        if record["status"] != "ACTIVE":
            return
        for product_id, quantity in record["quantities"].items():
            self.stock[product_id] -= quantity
            if self.stock[product_id] == 0:
                self.broker.publish("inventory-events", "inventory.stock-depleted",
                                    dict(productId=product_id))
        record["status"] = "DEDUCTED"
