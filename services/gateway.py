import asyncio
import os
import re
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from fastapi import Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from mocks.bank import MockBank
from .catalog import Catalog
from .common import Broker, Problem, ServiceClient, app_for
from .delivery import Delivery
from .inventory import Inventory
from .order import Order
from .payment import Payment


ROUTES = {
    "catalog": {
        "GET": r"/api/v1/products(?:/[^/]+)?",
    },
    "orders": {
        "POST": r"/api/v1/orders",
        "GET": r"/api/v1/orders/[^/]+",
    },
    "payments": {
        "POST": r"/api/v1/payments/webhook",
    },
    "delivery": {
        "GET": r"/api/v1/shipments/[^/]+/track",
    },
}
TARGETS = dict(catalog="catalog", orders="order", payments="payment", delivery="delivery")


class DemoPayment(BaseModel):
    status: Literal["SUCCESS", "DECLINED"]


def create_app(ttl=900, public_url="http://127.0.0.1:8000"):
    broker = Broker()
    bank = MockBank()
    client = ServiceClient()
    catalog = Catalog(broker)
    inventory = Inventory(broker)
    delivery = Delivery(broker)
    payment = Payment(broker, bank, public_url)
    order = Order(broker, client, ttl)
    client.apps.update(catalog=catalog.app, inventory=inventory.app, delivery=delivery.app,
                       payment=payment.app, order=order.app)

    @asynccontextmanager
    async def lifespan(app):
        worker = asyncio.create_task(broker.run())
        expiry = asyncio.create_task(order.expire_pending())
        try:
            yield
        finally:
            expiry.cancel()
            await asyncio.gather(expiry, return_exceptions=True)
            await broker.queue.join()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    gateway = app_for("api-gateway")
    gateway.router.lifespan_context = lifespan
    gateway.state.broker = broker
    gateway.state.inventory = inventory
    gateway.state.bank = bank
    client.apps["gateway"] = gateway

    def relay(response):
        headers = {key: value for key, value in response.headers.items()
                   if key in {"content-type", "allow"}}
        return Response(response.content, status_code=response.status_code, headers=headers)

    @gateway.get("/demo/bank/{payment_id}", response_class=HTMLResponse)
    async def bank_page(payment_id: UUID):
        amount = bank.sessions.get(str(payment_id))
        if amount is None:
            raise Problem(404, "Платёжная сессия не найдена")
        return HTMLResponse(f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><title>Тестовый банк PartsFlow</title>
<h1>Тестовый банк PartsFlow</h1><p>Сумма: {amount:.2f} ₽</p>
<button onclick="finish('SUCCESS')">Подтвердить оплату</button>
<button onclick="finish('DECLINED')">Отклонить оплату</button>
<p id="result"></p>
<script>
async function finish(status) {{
    const response = await fetch(location.pathname, {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{status}})
    }});
    document.getElementById('result').textContent =
        response.ok ? 'Вебхук принят' : await response.text();
}}
</script></html>""")

    @gateway.post("/demo/bank/{payment_id}")
    async def bank_notify(payment_id: UUID, body: DemoPayment):
        raw, signed = bank.webhook(str(payment_id), body.status)
        response = await client.request("gateway", "POST", "/payments/api/v1/payments/webhook",
                                        content=raw, headers={"X-Signature-SHA256": signed,
                                                              "Content-Type": "application/json"})
        return relay(response)

    @gateway.api_route("/{prefix}/{suffix:path}", methods=["GET", "POST", "PATCH"])
    async def forward(prefix: str, suffix: str, request: Request):
        path = "/" + suffix
        pattern = ROUTES.get(prefix, {}).get(request.method)
        if pattern is None or re.fullmatch(pattern, path) is None:
            raise Problem(404, "Маршрут не найден")
        headers = {key: request.headers[key] for key in
                   ("content-type", "idempotency-key", "x-signature-sha256") if key in request.headers}
        response = await client.request(TARGETS[prefix], request.method, path,
                                        params=request.query_params.multi_items(),
                                        content=await request.body(), headers=headers)
        return relay(response)

    return gateway


def from_environment():
    return create_app(ttl=int(os.getenv("PARTSFLOW_TTL_SECONDS", "900")),
                      public_url=os.getenv("PARTSFLOW_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/"))
