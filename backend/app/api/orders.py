from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import CurrentUser, DbSession
from app.services import checkout, orders

router = APIRouter(prefix="/api/orders", tags=["orders"])


class PreviewIn(BaseModel):
    max_total_inr: int | None = Field(default=None, gt=0)


class PlaceIn(BaseModel):
    confirmation_id: str = Field(max_length=200)
    approve_high_value: bool = False


@router.post("/preview")
def preview(body: PreviewIn, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "preview": checkout.preview_order(db, user, body.max_total_inr)}


@router.post("", status_code=201)
def place(body: PlaceIn, user: CurrentUser, db: DbSession):
    order = checkout.place_order(db, user, body.confirmation_id, body.approve_high_value)
    return JSONResponse({"ok": True, "order": order}, status_code=200 if order["idempotent_replay"] else 201)


@router.get("")
def list_my_orders(user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, **orders.list_orders(db, user)}


@router.get("/{order_id}")
def get_order(order_id: str, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "order": orders.track_order(db, user, order_id)}


@router.post("/{order_id}/cancel")
def cancel(order_id: str, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "order": orders.cancel_order(db, user, order_id)}
