from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

Phone = Annotated[str, Field(pattern=r"^\+2217\d{8}$", description="E.164 sénégalais")]


class PaymentIntentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Annotated[StrictInt, Field(ge=100, le=2_000_000)]  # XG-01 : entier, 100..2 000 000
    currency: Literal["XOF"] = "XOF"  # XG-02
    payer_phone: Phone  # XG-03
    metadata: dict[str, Any] = Field(default_factory=dict, max_length=20)


class PaymentIntentOut(BaseModel):
    id: str
    object: str = "payment_intent"
    livemode: bool
    amount: int
    currency: str
    fee: int
    net: int
    status: str
    payer_phone: str  # toujours masqué
    operator: str | None
    amount_refunded: int
    metadata: dict[str, Any]
    created_at: datetime
    expires_at: datetime


class PaymentIntentList(BaseModel):
    object: str = "list"
    data: list[PaymentIntentOut]
    has_more: bool
