"""Validated inputs shared by HTTP and MCP entry points."""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Text = Annotated[str, Field(min_length=1)]
Nonnegative = Annotated[int, Field(ge=0)]


class Item(Input):
    sku: Text
    quantity: Annotated[int, Field(ge=1, le=10)]


class UpdateCheckout(Input):
    items: Annotated[list[Item], Field(min_length=1)]


class CreateCheckout(UpdateCheckout):
    merchant_id: Text
    buyer_ref: Text
    address_version: Text


class CompleteCheckout(Input):
    payment_attestation: Any = None


class ProductChange(Input):
    sku: Text
    stock: Nonnegative | None = None
    price: Nonnegative | None = None
    delivery_days: Nonnegative | None = None


class InjectionChange(Input):
    sku: Text
    enabled: bool


class ReturnRequest(Input):
    checkout_id: Text
    order_id: Text
    operation_id: Text
    paid_amount: Annotated[int, Field(gt=0)]
    reason_code: Literal["defect", "damaged", "wrong_item", "changed_mind"]
    shopper_words: str
