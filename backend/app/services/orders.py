"""Order lifecycle: tracking, cancellation and the simulated status progression.

Status is derived from `placed_at` and `STATUS_STEP_SECONDS`:
PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED (one step per interval).
The derived status is persisted (with one event per transition) whenever an order is read or the
background ticker runs, so progress survives restarts. Terminal states never change.
"""

import asyncio
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Order, OrderStatusEvent, Restaurant, User
from app.policy import ErrorCode, PolicyError

log = logging.getLogger("twiggy.orders")

STATUS_SEQUENCE = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})
TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})
ACTIVE_STATUSES = tuple(s for s in STATUS_SEQUENCE if s not in TERMINAL_STATUSES)


def iso(dt: datetime | None) -> str | None:
    """API timestamps are always UTC ISO-8601, whatever the DB session time zone is."""
    return dt.astimezone(UTC).isoformat() if dt is not None else None


def derived_status(placed_at: datetime, now: datetime, step_seconds: int) -> str:
    elapsed = max(0.0, (now - placed_at).total_seconds())
    idx = min(int(elapsed // max(step_seconds, 1)), len(STATUS_SEQUENCE) - 1)
    return STATUS_SEQUENCE[idx]


def advance(order: Order, now: datetime, step_seconds: int | None = None) -> bool:
    """Move the order forward to its derived status. Returns True if it changed."""
    if order.status in TERMINAL_STATUSES:
        return False
    step = step_seconds or get_settings().status_step_seconds
    current = STATUS_SEQUENCE.index(order.status)
    target = STATUS_SEQUENCE.index(derived_status(order.placed_at, now, step))
    if target <= current:
        return False
    for idx in range(current + 1, target + 1):
        at = order.placed_at + timedelta(seconds=idx * step)
        order.events.append(OrderStatusEvent(old_status=STATUS_SEQUENCE[idx - 1], new_status=STATUS_SEQUENCE[idx],
                                             at=at))
    order.status = STATUS_SEQUENCE[target]
    order.updated_at = now
    return True


def _load_owned(db: Session, user: User, order_id: str, lock: bool) -> Order:
    oid = (order_id or "").strip()
    not_found = PolicyError(ErrorCode.NOT_FOUND, "Order not found.", {"order_id": order_id})
    if not oid or len(oid) > 64:
        raise not_found
    stmt = select(Order).where(Order.id == oid, Order.user_id == user.id)
    if lock:
        stmt = stmt.with_for_update()
    order = db.scalar(stmt.execution_options(populate_existing=True))
    if order is None:
        raise not_found
    return order


def track_order(db: Session, user: User, order_id: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    order = _load_owned(db, user, order_id, lock=True)
    if advance(order, now):
        db.flush()
    return order_view(db, order, now)


def cancel_order(db: Session, user: User, order_id: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    order = _load_owned(db, user, order_id, lock=True)
    advance(order, now)
    if order.status == "CANCELLED":
        return order_view(db, order, now) | {"already_cancelled": True}
    if order.status not in CANCELABLE_STATUSES:
        db.flush()
        raise PolicyError(ErrorCode.NOT_CANCELABLE,
                          f"Order is {order.status} and can no longer be cancelled "
                          "(cancellation is allowed only while PLACED or ACCEPTED).",
                          {"order_id": order.id, "status": order.status})
    order.events.append(OrderStatusEvent(old_status=order.status, new_status="CANCELLED", at=now))
    order.status = "CANCELLED"
    order.cancelled_at = now
    order.updated_at = now
    db.flush()
    return order_view(db, order, now) | {"already_cancelled": False}


def list_orders(db: Session, user: User, limit: int = 10, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    rows = list(db.scalars(select(Order).where(Order.user_id == user.id)
                           .order_by(Order.placed_at.desc()).limit(limit).with_for_update()))
    for o in rows:
        advance(o, now)
    db.flush()
    views = [order_view(db, o, now) for o in rows]
    return {"orders": views, "active_order_ids": [v["order_id"] for v in views if v["status"] in ACTIVE_STATUSES]}


def advance_active_orders(db: Session, now: datetime | None = None, batch: int = 200) -> int:
    now = now or datetime.now(UTC)
    rows = db.scalars(select(Order).where(Order.status.in_(ACTIVE_STATUSES)).order_by(Order.placed_at)
                      .limit(batch).with_for_update(skip_locked=True))
    changed = sum(1 for o in rows if advance(o, now))
    db.flush()
    return changed


def active_order_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Order).where(Order.status.in_(ACTIVE_STATUSES))) or 0


def order_view(db: Session, order: Order, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    restaurant = db.get(Restaurant, order.restaurant_id)
    step = get_settings().status_step_seconds
    next_status_at = None
    if order.status not in TERMINAL_STATUSES:
        idx = STATUS_SEQUENCE.index(order.status)
        next_status_at = iso(order.placed_at + timedelta(seconds=(idx + 1) * step))
    return {
        "order_id": order.id,
        "status": order.status,
        "restaurant": {"restaurant_id": restaurant.id, "name": restaurant.name, "city": restaurant.city},
        "items": [
            {"dish_id": i.dish_id, "name": i.dish_name, "unit_price_inr": i.unit_price_inr, "quantity": i.quantity,
             "line_total_inr": i.unit_price_inr * i.quantity, "veg_type": i.veg_type,
             "jain_friendly": i.jain_friendly, "allergens": i.allergens}
            for i in order.items
        ],
        "total_inr": order.total_inr,
        "eta_minutes": order.eta_minutes,
        "placed_at": iso(order.placed_at),
        "estimated_delivery_at": iso(order.placed_at + timedelta(minutes=order.eta_minutes)),
        "next_status_at": next_status_at,
        "delivery": {"city": order.delivery_city, "address": order.delivery_address},
        "cancelable": order.status in CANCELABLE_STATUSES,
        "cancelled_at": iso(order.cancelled_at),
        "timeline": [{"status": e.new_status, "at": iso(e.at)} for e in order.events],
    }


# ---------------------------------------------------------------------------
# Background ticker: runs only while active orders exist; sleeps until woken otherwise.
# ---------------------------------------------------------------------------

class StatusTicker:
    def __init__(self) -> None:
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def notify(self) -> None:
        """Thread-safe: called after an order is placed."""
        with self._lock:
            loop, wake = self._loop, self._wake
        if loop is not None and wake is not None and not loop.is_closed():
            loop.call_soon_threadsafe(wake.set)

    async def run(self) -> None:
        from app.db import session_scope

        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._wake = asyncio.Event()
        step = get_settings().status_step_seconds
        while True:
            try:
                def tick() -> int:
                    with session_scope() as s:
                        advance_active_orders(s)
                        return active_order_count(s)

                remaining = await asyncio.to_thread(tick)
            except Exception:  # noqa: BLE001
                log.exception("status ticker iteration failed")
                remaining = 1
            self._wake.clear()
            timeout = max(1.0, step / 2) if remaining else None
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                await asyncio.sleep(1.0)  # let the placing transaction commit before the next tick
            except TimeoutError:
                pass


ticker = StatusTicker()
