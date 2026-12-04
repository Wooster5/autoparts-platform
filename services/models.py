from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Quantity = Annotated[int, Field(strict=True, gt=0)]
Money = Annotated[Decimal, Field(gt=0, decimal_places=2, max_digits=14)]


class Item(BaseModel):
    productId: UUID
    quantity: Quantity


class CreateOrder(BaseModel):
    deliveryAddress: Text
    deliverySlotId: UUID
    items: Annotated[list[Item], Field(min_length=1)]


class CreateReservation(BaseModel):
    orderId: UUID
    ttlSeconds: Annotated[int, Field(strict=True, gt=0)]
    items: Annotated[list[Item], Field(min_length=1)]


class Quote(BaseModel):
    address: Text
    slotId: UUID


class CreatePayment(BaseModel):
    orderId: UUID
    amount: Money
    currency: Text


class BankWebhook(BaseModel):
    transactionId: Text
    externalPaymentId: UUID
    status: Literal["SUCCESS", "DECLINED"]
    amount: Money


class Refund(BaseModel):
    reason: Text


class UpdateStatus(BaseModel):
    status: Literal["PAID", "CANCELLED", "COMPLETED"]
    reason: str | None = None
