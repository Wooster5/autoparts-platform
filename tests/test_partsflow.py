import asyncio
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from services.catalog import PRODUCT_ID
from services.common import Idempotency, Problem
from services.delivery import SLOT_ID
from services.gateway import create_app
from services.inventory import quantities
from services.models import Item, Quote


ORDERS = "/orders/api/v1/orders"
PRODUCTS = "/catalog/api/v1/products"
WEBHOOK = "/payments/api/v1/payments/webhook"
TRACK = "/delivery/api/v1/shipments/{id}/track"


class UnitTests(unittest.TestCase):
    def test_quantity_aggregation(self):
        items = [Item(productId=PRODUCT_ID, quantity=2), Item(productId=PRODUCT_ID, quantity=3)]
        self.assertEqual(quantities(items), {PRODUCT_ID: 5})

    def test_idempotency_replay_and_conflict(self):
        storage = Idempotency()
        key = uuid4()
        quote = Quote(address="Москва", slotId=SLOT_ID)
        storage.save(key, quote, {"cost": 350})
        storage.get(key, quote)["cost"] = 0
        self.assertEqual(storage.get(key, quote), {"cost": 350})
        with self.assertRaises(Problem) as ctx:
            storage.get(key, Quote(address="Тула", slotId=SLOT_ID))
        self.assertEqual(ctx.exception.status, 409)


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def app(self):
        return create_app()

    async def asyncSetUp(self):
        self.gateway = self.app()
        lifespan = self.gateway.router.lifespan_context(self.gateway)
        await self.enterAsyncContext(lifespan)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.gateway), base_url="http://127.0.0.1:8000"
        ))

    async def create(self, quantity=2, key=None):
        return await self.client.post(ORDERS, headers={"Idempotency-Key": key or str(uuid4())},
                                      json=dict(deliveryAddress="Москва, Тверская, 12",
                                                deliverySlotId=SLOT_ID,
                                                items=[dict(productId=PRODUCT_ID, quantity=quantity)]))

    async def pay(self, order, status):
        response = await self.client.post(order["paymentUrl"], json={"status": status})
        self.assertEqual(response.status_code, 200, response.text)
        await self.gateway.state.broker.queue.join()

    async def test_success_and_duplicates(self):
        key = str(uuid4())
        first = await self.create(key=key)
        self.assertEqual(first.status_code, 201, first.text)
        order = first.json()
        self.assertEqual(order["status"], "PENDING_PAYMENT")
        self.assertEqual(order["totalAmount"], 9350)
        self.assertEqual((await self.create(key=key)).json(), order)
        self.assertEqual((await self.create(1, key)).status_code, 409)
        await self.pay(order, "SUCCESS")
        await self.pay(order, "SUCCESS")
        state = (await self.client.get(f"{ORDERS}/{order['orderId']}")).json()
        self.assertEqual(state["status"], "PAID")
        shipment = await self.client.get(TRACK.format(id=order["orderId"]))
        self.assertEqual(shipment.json()["status"], "CREATED")
        self.assertEqual(self.gateway.state.inventory.stock[PRODUCT_ID], 3)

    async def test_declined_payment_releases_reservation(self):
        order = (await self.create(5)).json()
        conflict = await self.create(5)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.headers["content-type"], "application/problem+json")
        await self.pay(order, "DECLINED")
        state = (await self.client.get(f"{ORDERS}/{order['orderId']}")).json()
        self.assertEqual(state["status"], "CANCELLED")
        self.assertEqual((await self.client.get(TRACK.format(id=order["orderId"]))).status_code, 404)
        self.assertEqual((await self.create(5)).status_code, 201)

    async def test_concurrent_orders_cannot_oversell(self):
        responses = await asyncio.gather(self.create(5), self.create(5))
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])

    async def test_depletion_hides_catalog_item(self):
        order = (await self.create(5)).json()
        await self.pay(order, "SUCCESS")
        self.assertEqual((await self.client.get(PRODUCTS)).json()["items"], [])

    async def test_invalid_key_signature_and_internal_route(self):
        result = await self.create(key="invalid")
        self.assertEqual(result.status_code, 400)
        self.assertEqual(result.json()["status"], 400)
        result = await self.client.post(WEBHOOK, json={}, headers={"X-Signature-SHA256": "bad"})
        self.assertEqual(result.status_code, 401)
        result = await self.client.post("/inventory/internal/v1/reservations", json={})
        self.assertEqual(result.status_code, 404)

    async def test_create_payment_error_releases_reservation(self):
        with patch("mocks.bank.MockBank.create_session", side_effect=RuntimeError("банк недоступен")):
            failure = await self.create(5)
        self.assertEqual(failure.status_code, 500)
        await self.gateway.state.broker.queue.join()
        self.assertEqual((await self.create(5)).status_code, 201)


class ExpiryTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_and_late_payment_refund(self):
        gateway = create_app(ttl=1)
        async with gateway.router.lifespan_context(gateway):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway),
                                         base_url="http://127.0.0.1:8000") as client:
                response = await client.post(ORDERS, headers={"Idempotency-Key": str(uuid4())},
                                             json=dict(deliveryAddress="Москва",
                                                       deliverySlotId=SLOT_ID,
                                                       items=[dict(productId=PRODUCT_ID, quantity=5)]))
                self.assertEqual(response.status_code, 201, response.text)
                order = response.json()
                await asyncio.sleep(1.3)
                await gateway.state.broker.queue.join()
                status = (await client.get(f"{ORDERS}/{order['orderId']}")).json()["status"]
                self.assertEqual(status, "CANCELLED")
                response = await client.post(order["paymentUrl"], json={"status": "SUCCESS"})
                self.assertEqual(response.status_code, 200)
                await gateway.state.broker.queue.join()
                payment_id = order["paymentUrl"].rsplit("/", 1)[-1]
                self.assertIn(payment_id, gateway.state.bank.refunds)
                self.assertEqual(gateway.state.inventory.available(PRODUCT_ID), 5)
                self.assertEqual(gateway.state.broker.failed, [])
