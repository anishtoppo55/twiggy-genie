"""Two-phase checkout.

preview_order: revalidate the cart, compute total and ETA, and issue a random, short-lived, single-use
confirmation ID bound to (user, cart, cart version, exact snapshot). Only its SHA-256 is stored.

place_order: inside one transaction, lock the confirmation and the cart, verify everything again, then
create the order with immutable item snapshots, consume the confirmation and clear the cart.
"""

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Cart, Order, OrderConfirmation, OrderItem, OrderStatusEvent, User
from app.policy import ErrorCode, PolicyError, requires_high_value
from app.services import cart as cart_svc
from app.services.orders import iso, order_view, ticker


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def snapshot_hash(db: Session, user_id: str, cart: Cart) -> str:
    snap: dict[str, Any] = {
        "user_id": user_id,
        "cart_id": cart.id,
        "version": cart.version,
        "restaurant_id": cart.restaurant_id,
        "max_total_inr": cart.max_total_inr,
        "items": sorted([i.dish_id, i.quantity, i.dish.price_inr] for i in cart.items),
    }
    group = cart_svc.open_group(db, user_id)
    if group is not None:  # a group order is bound to who was in the group at preview time
        snap["group_members"] = sorted(m.user_id for m in group.members)
    return hashlib.sha256(json.dumps(snap, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _raise_first_problem(problems: list[dict[str, Any]]) -> None:
    if problems:
        first = problems[0]
        raise PolicyError(ErrorCode(first["code"]), first["message"], {"problems": problems})


def preview_order(db: Session, user: User, max_total_inr: int | None = None,
                  now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = get_settings()
    if max_total_inr is not None:
        cart_svc.set_max_total(db, user, max_total_inr)
    cart = cart_svc.get_cart(db, user, lock=True)
    if not cart.items:
        raise PolicyError(ErrorCode.CART_EMPTY, "Your cart is empty. Add dishes before previewing an order.")
    _raise_first_problem(cart_svc.cart_problems(db, user, cart, now))

    view = cart_svc.view_cart(db, user, cart, now)
    total = view["total_inr"]
    high_value = requires_high_value(total, settings.high_value_threshold_inr)

    token = secrets.token_urlsafe(32)
    expires_at = now + timedelta(seconds=settings.confirmation_ttl_seconds)
    db.add(OrderConfirmation(
        token_hash=_hash_token(token), user_id=user.id, cart_id=cart.id, cart_version=cart.version,
        snapshot_hash=snapshot_hash(db, user.id, cart), total_inr=total, requires_high_value=high_value,
        created_at=now, expires_at=expires_at,
    ))
    db.flush()

    p = user.profile
    return {
        "confirmation_id": token,
        "expires_at": iso(expires_at),
        "expires_in_seconds": settings.confirmation_ttl_seconds,
        "cart_version": cart.version,
        "restaurant": view["restaurant"],
        "items": view["items"],
        "subtotal_inr": view["subtotal_inr"],
        "delivery_fee_inr": 0,
        "taxes_inr": 0,
        "total_inr": total,
        "eta_minutes": view["eta_minutes"],
        "max_total_inr": cart.max_total_inr,
        "default_budget_inr": p.default_budget_inr,
        "requires_high_value_approval": high_value,
        "high_value_threshold_inr": settings.high_value_threshold_inr,
        "delivery": {"city": p.city, "address": p.address,
                     "location_basis": "profile coordinates" if p.lat is not None else "city centre"},
        "warnings": view["warnings"],
        "next_step": (
            "Show this exact preview to the user and get explicit confirmation before calling place_order "
            "with this confirmation_id."
            + (" The total is above ₹2,000, so a second explicit approval is required "
               "(place_order with approve_high_value=true)." if high_value else "")
        ),
    }


def place_order(db: Session, user: User, confirmation_id: str, approve_high_value: bool = False,
                now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = get_settings()
    token = (confirmation_id or "").strip()
    invalid = PolicyError(ErrorCode.CONFIRMATION_INVALID,
                          "Unknown or invalid confirmation_id. Call preview_order to get a fresh one.")
    if not token:
        raise invalid

    conf = db.scalar(
        select(OrderConfirmation).where(OrderConfirmation.token_hash == _hash_token(token))
        .with_for_update().execution_options(populate_existing=True)
    )
    if conf is None or conf.user_id != user.id:
        raise invalid

    if conf.consumed_at is not None:
        if conf.order_id is None:
            raise invalid
        order = db.get(Order, conf.order_id, populate_existing=True)
        return order_view(db, order, now) | {"idempotent_replay": True}

    if now >= conf.expires_at:
        raise PolicyError(ErrorCode.CONFIRMATION_EXPIRED,
                          "This confirmation has expired. Call preview_order again and re-confirm with the user.",
                          {"expired_at": iso(conf.expires_at)})

    cart = cart_svc.get_cart(db, user, lock=True)
    if cart.id != conf.cart_id or cart.version != conf.cart_version or not cart.items \
            or snapshot_hash(db, user.id, cart) != conf.snapshot_hash:
        raise PolicyError(ErrorCode.CART_CHANGED,
                          "The cart or its prices changed after the preview. Call preview_order again.")

    _raise_first_problem(cart_svc.cart_problems(db, user, cart, now))

    total = sum(i.dish.price_inr * i.quantity for i in cart.items)
    if total != conf.total_inr:
        raise PolicyError(ErrorCode.CART_CHANGED, "The cart total changed after the preview.")
    if (conf.requires_high_value or requires_high_value(total, settings.high_value_threshold_inr)) \
            and not approve_high_value:
        raise PolicyError(ErrorCode.HIGH_VALUE_APPROVAL_REQUIRED,
                          f"The total ₹{total} is above ₹{settings.high_value_threshold_inr}. Ask the user for a "
                          "second explicit approval, then call place_order again with approve_high_value=true.",
                          {"total_inr": total, "threshold_inr": settings.high_value_threshold_inr})

    restaurant = cart.items[0].dish.restaurant
    order = Order(
        user_id=user.id, restaurant_id=restaurant.id, total_inr=total, status="PLACED",
        delivery_address=user.profile.address, delivery_city=user.profile.city,
        eta_minutes=cart_svc.compute_eta(user, restaurant, [i.dish for i in cart.items]),
        placed_at=now, updated_at=now,
    )
    order.items = [
        OrderItem(dish_id=i.dish_id, dish_name=i.dish.name, unit_price_inr=i.dish.price_inr, quantity=i.quantity,
                  veg_type=i.dish.veg_type, jain_friendly=i.dish.jain_friendly, allergens=i.dish.allergens)
        for i in cart.items
    ]
    order.events = [OrderStatusEvent(old_status=None, new_status="PLACED", at=now)]
    db.add(order)
    db.flush()

    conf.consumed_at = now
    conf.order_id = order.id
    cart_svc.clear_cart(db, user)
    group = cart_svc.open_group(db, user.id, lock=True)
    if group is not None:  # the group order is done; the owner's next cart is a solo cart again
        group.status, group.order_id, group.closed_at = "ordered", order.id, now
    db.flush()
    ticker.notify()
    return order_view(db, order, now) | {"idempotent_replay": False}
