from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth import CurrentUser, DbSession
from app.policy import MAX_QUANTITY
from app.services import cart as cart_svc

router = APIRouter(prefix="/api/cart", tags=["cart"])


class AddItemIn(BaseModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, ge=1, le=MAX_QUANTITY)
    max_total_inr: int | None = Field(default=None, gt=0)


class UpdateItemIn(BaseModel):
    quantity: int = Field(ge=0, le=MAX_QUANTITY)


class ReplaceItemIn(BaseModel):
    new_dish_id: str = Field(min_length=1, max_length=16)
    quantity: int | None = Field(default=None, ge=1, le=MAX_QUANTITY)


class MaxTotalIn(BaseModel):
    max_total_inr: int | None = Field(default=None, gt=0)


def _out(db, user, cart=None) -> dict:
    return {"ok": True, "cart": cart_svc.view_cart(db, user, cart)}


@router.get("")
def get_cart(user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user)


@router.post("/items")
def add_item(body: AddItemIn, user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.add_item(db, user, body.dish_id, body.quantity, body.max_total_inr))


@router.patch("/items/{dish_id}")
def update_item(dish_id: str, body: UpdateItemIn, user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.update_item(db, user, dish_id, body.quantity))


@router.delete("/items/{dish_id}")
def remove_item(dish_id: str, user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.remove_item(db, user, dish_id))


@router.post("/items/{dish_id}/replace")
def replace_item(dish_id: str, body: ReplaceItemIn, user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.replace_item(db, user, dish_id, body.new_dish_id, body.quantity))


@router.put("/max-total")
def set_max_total(body: MaxTotalIn, user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.set_max_total(db, user, body.max_total_inr))


@router.delete("")
def clear_cart(user: CurrentUser, db: DbSession) -> dict:
    return _out(db, user, cart_svc.clear_cart(db, user))
