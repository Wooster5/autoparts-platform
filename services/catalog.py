from math import ceil
from uuid import UUID

from fastapi import Query

from .common import Problem, app_for


PRODUCT_ID = "3fa85f64-5717-4562-b3fc-2c963f66afa6"


class Catalog:
    def __init__(self, broker):
        self.products = {
            PRODUCT_ID: dict(id=PRODUCT_ID, sku="P85020", title="Колодки тормозные",
                             brand="Brembo", price=4500.00, isActive=True)
        }
        broker.subscribe("inventory-events", "inventory.stock-depleted", self.hide_product)
        self.app = app_for("catalog-service")
        self.app.get("/api/v1/products")(self.search)
        self.app.get("/api/v1/products/{id}")(self.detail)
        self.app.get("/internal/v1/products/{id}")(self.snapshot)

    def product(self, id):
        product = self.products.get(str(id))
        if product is None:
            raise Problem(404, "Товар не найден")
        return product

    def card(self, product):
        return {key: product[key] for key in ("id", "sku", "title", "brand", "price")}

    async def search(self, query: str = "", page: int = Query(1, ge=1),
                     size: int = Query(20, ge=1)):
        query = query.casefold()
        items = [self.card(product) for product in self.products.values()
                 if product["isActive"] and any(query in product[key].casefold()
                                               for key in ("sku", "title"))]
        return dict(items=items[(page - 1) * size:page * size], totalElements=len(items),
                    totalPages=ceil(len(items) / size), currentPage=page)

    async def detail(self, id: UUID):
        return self.card(self.product(id))

    async def snapshot(self, id: UUID):
        product = self.product(id)
        return {key: product[key] for key in ("id", "price", "isActive")}

    async def hide_product(self, payload):
        self.product(payload["productId"])["isActive"] = False
