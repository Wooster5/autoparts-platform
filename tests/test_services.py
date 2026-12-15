import unittest
from uuid import uuid4

from services.catalog import Catalog, PRODUCT_ID
from services.common import Broker, Problem
from services.delivery import Delivery, SLOT_ID
from services.inventory import Inventory
from services.models import CreateReservation, Item, Quote


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_hides_depleted_product(self):
        catalog = Catalog(Broker())
        result = await catalog.search("p85020", 1, 10)
        self.assertEqual(result["items"][0]["id"], PRODUCT_ID)
        await catalog.hide_product({"productId": PRODUCT_ID})
        self.assertEqual((await catalog.search("p85020", 1, 10))["items"], [])

    async def test_inventory_replay_and_release(self):
        inventory = Inventory(Broker())
        body = CreateReservation(orderId=uuid4(), ttlSeconds=900,
                                 items=[Item(productId=PRODUCT_ID, quantity=3)])
        key = uuid4()
        hold = await inventory.reserve(body, key)
        self.assertEqual(await inventory.reserve(body, key), hold)
        self.assertEqual(inventory.available(PRODUCT_ID), 2)
        inventory.release_hold(hold["reservationId"])
        self.assertEqual(inventory.available(PRODUCT_ID), 5)

    async def test_delivery_quote(self):
        delivery = Delivery(Broker())
        quote = await delivery.quote(Quote(address="Москва", slotId=SLOT_ID))
        self.assertEqual(quote["cost"], 351)
        with self.assertRaises(Problem) as error:
            await delivery.quote(Quote(address="Москва", slotId=uuid4()))
        self.assertEqual(error.exception.status, 400)
