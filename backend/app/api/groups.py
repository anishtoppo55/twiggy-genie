"""Group carts: invite code, shared cart, combined restrictions. Checkout stays /api/orders (owner only)."""

from typing import Annotated

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field

from app.auth import CurrentUser, DbSession
from app.config import get_settings
from app.policy import MAX_QUANTITY
from app.ratelimit import limiter
from app.services import groups as group_svc

router = APIRouter(prefix="/api/groups", tags=["groups"])
_settings = get_settings()

Code = Annotated[str, Path(min_length=4, max_length=20)]


class JoinIn(BaseModel):
    invite_code: str = Field(min_length=4, max_length=20)


class AddItemIn(BaseModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, ge=1, le=MAX_QUANTITY)


class UpdateItemIn(BaseModel):
    quantity: int = Field(ge=0, le=MAX_QUANTITY)


@router.get("")
def my_groups(user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, **group_svc.my_groups(db, user)}


@router.post("", status_code=201)
def create_group(user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.create_group(db, user)}


@router.post("/join")
@limiter.limit(_settings.auth_rate_limit)  # invite codes are the only secret, so slow down guessing
def join_group(request: Request, body: JoinIn, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.join_group(db, user, body.invite_code)}


@router.get("/{code}")
def get_group(code: Code, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.group_view(db, user, group_svc.get_group(db, user, code))}


@router.get("/{code}/menu")
def group_menu(code: Code, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "menu": group_svc.group_menu(db, user, code)}


@router.post("/{code}/items")
def add_item(code: Code, body: AddItemIn, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.add_item(db, user, code, body.dish_id, body.quantity)}


@router.patch("/{code}/items/{dish_id}")
def update_item(code: Code, dish_id: str, body: UpdateItemIn, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.update_item(db, user, code, dish_id, body.quantity)}


@router.delete("/{code}/items/{dish_id}")
def remove_item(code: Code, dish_id: str, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "group": group_svc.remove_item(db, user, code, dish_id)}


@router.post("/{code}/leave")
def leave_group(code: Code, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, **group_svc.leave_group(db, user, code)}


@router.delete("/{code}")
def disband_group(code: Code, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, **group_svc.disband_group(db, user, code)}
