import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from fastapi.sse import KEEPALIVE_COMMENT, EventSourceResponse, format_sse_event
from pydantic import BaseModel, Field

from app.auth import CurrentUser, DbSession
from app.db import session_scope
from app.models import User
from app.services import checkout, orders

KEEPALIVE_SECONDS = 15.0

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


@router.get("/{order_id}/events", responses={200: {"content": {"text/event-stream": {}}}})
async def order_events(order_id: str, user: CurrentUser) -> EventSourceResponse:
    """Pushed tracking (SSE): one `snapshot` event with the order (the same body as GET /api/orders/{id}), then a
    `status` event each time the status task or a cancellation moves it. The stream ends after DELIVERED or
    CANCELLED. Another user's or an unknown order is a plain 404 JSON before the stream starts."""
    await asyncio.to_thread(_read, user, order_id)  # NOT_FOUND / auth errors surface as JSON here

    async def events() -> AsyncIterator[bytes]:
        sub = orders.order_events.subscribe(order_id)  # subscribe before reading, so no change is missed
        try:
            view = await asyncio.to_thread(_read, user, order_id)
            yield _sse("snapshot", view)
            while view["status"] not in orders.TERMINAL_STATUSES:
                try:
                    await asyncio.wait_for(sub.changed.wait(), timeout=KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield KEEPALIVE_COMMENT
                    continue
                sub.changed.clear()
                new = await asyncio.to_thread(_read, user, order_id)
                if new["status"] != view["status"]:
                    yield _sse("status", new)
                view = new
        finally:
            sub.close()

    return EventSourceResponse(events(), headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _read(user: User, order_id: str) -> dict:
    with session_scope() as s:
        return orders.track_order(s, user, order_id)


def _sse(event: str, data: dict) -> bytes:
    return format_sse_event(event=event, data_str=json.dumps(data, ensure_ascii=False, default=str))


@router.post("/{order_id}/cancel")
def cancel(order_id: str, user: CurrentUser, db: DbSession) -> dict:
    return {"ok": True, "order": orders.cancel_order(db, user, order_id)}
