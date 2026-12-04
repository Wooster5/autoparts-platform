from uuid import UUID

from .common import Problem, app_for, now
from .models import Quote


SLOT_ID = "a7c29e1e-45fa-4a57-8e6d-21e33b5c8911"


class Delivery:
    def __init__(self, broker):
        self.slots = {SLOT_ID: dict(cost=350.00, estimatedDays=1)}
        self.shipments = {}
        broker.subscribe("order-events", "order.paid", self.schedule)
        self.app = app_for("delivery-service")
        self.app.post("/internal/v1/shipments/quote")(self.quote)
        self.app.get("/api/v1/shipments/{id}/track")(self.track)

    async def quote(self, body: Quote):
        slot = self.slots.get(str(body.slotId))
        if slot is None:
            raise Problem(400, "Интервал доставки недоступен")
        return slot

    async def track(self, id: UUID):
        shipment = self.shipments.get(str(id))
        if shipment is None:
            raise Problem(404, "Отправление не найдено")
        return {key: shipment[key] for key in ("shipmentId", "status", "updatedAt")}

    async def schedule(self, payload):
        order_id = payload["orderId"]
        self.shipments.setdefault(order_id, dict(shipmentId=order_id, status="CREATED",
                                                updatedAt=now().isoformat(),
                                                address=payload["deliveryAddress"],
                                                slotId=payload["deliverySlotId"]))
