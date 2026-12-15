"""Run one lab service with its own in-memory broker."""
import os

from .catalog import Catalog
from .common import Broker
from .delivery import Delivery
from .inventory import Inventory

services = {"catalog": Catalog, "inventory": Inventory, "delivery": Delivery}
app = services[os.environ["SERVICE"]](Broker()).app


@app.get("/health")
async def health():
    return {"service": app.title}
