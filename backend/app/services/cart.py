"""Server-side cart. Every mutation re-validates diet, allergens, open status, the single-restaurant rule
and the hard cap, and is all-or-nothing (the cart row is locked for the duration of the transaction).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Cart, CartGroup, CartItem, Dish, Restaurant, User
from app.policy import (
    MAX_QUANTITY,
    ErrorCode,
    PolicyError,
    allergen_conflicts,
    dish_allowed,
    eta_minutes,
    haversine_km,
    is_restaurant_open,
    requires_high_value,
    user_location,
)
from app.services.users import user_allergens


def _norm_id(dish_id: str) -> str:
    return (dish_id or "").strip().upper()


def get_cart(db: Session, user: User, *, lock: bool = False) -> Cart:
    """Return the user's cart, creating it if needed. `lock=True` takes a row lock (SELECT … FOR UPDATE)."""
    db.execute(insert(Cart).values(id=_new_id(), user_id=user.id, version=0)
               .on_conflict_do_nothing(index_elements=["user_id"]))
    stmt = select(Cart).where(Cart.user_id == user.id)
    if lock:
        stmt = stmt.with_for_update()
    cart = db.scalar(stmt.execution_options(populate_existing=True))
    assert cart is not None
    return cart


def _new_id() -> str:
    import uuid

    return str(uuid.uuid4())


@dataclass
class Diner:
    """Someone whose diet and allergens a cart must respect. `label` is None for a solo cart ("your")."""

    user: User
    allergens: list[str]
    label: str | None = None


def open_group(db: Session, owner_id: str, *, lock: bool = False) -> CartGroup | None:
    """The owner's open group order, if any (the owner's cart is then the group cart)."""
    stmt = select(CartGroup).where(CartGroup.owner_id == owner_id, CartGroup.status == "open")
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt.execution_options(populate_existing=True))


def member_label(user: User, fallback: str) -> str:
    return (user.profile.name or "").strip() or fallback


def cart_diners(db: Session, owner: User) -> list[Diner]:
    """Everyone eating from `owner`'s cart: just the owner, or the owner plus every member of their open group."""
    group = open_group(db, owner.id)
    if group is None:
        return [Diner(owner, user_allergens(db, owner.id))]
    diners = [Diner(owner, user_allergens(db, owner.id), member_label(owner, "the group owner"))]
    for i, m in enumerate(group.members, start=1):
        diners.append(Diner(m.user, user_allergens(db, m.user_id), member_label(m.user, f"group member {i}")))
    return diners


def check_dish_restrictions(user: User, dish: Dish, allergens: list[str], who: str | None = None) -> None:
    """Raise PolicyError if the dish breaks this person's diet or allergens. `who` names them in group carts."""
    whose = f"{who}'s" if who else "your"
    extra = {"group_member": who} if who else {}
    if not dish_allowed(user.profile.diet, dish):
        raise PolicyError(
            ErrorCode.DIET_CONFLICT,
            f"{dish.name} ({dish.id}) is {dish.veg_type}"
            f"{'' if dish.jain_friendly else ', not Jain-friendly'}; {whose} diet is {user.profile.diet}.",
            {"dish_id": dish.id, "veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly,
             "diet": user.profile.diet, **extra},
        )
    conflicts = allergen_conflicts(allergens, dish.allergens)
    if conflicts:
        raise PolicyError(ErrorCode.ALLERGEN_CONFLICT,
                          f"{dish.name} ({dish.id}) contains {', '.join(conflicts)}, which is in {whose} allergy list.",
                          {"dish_id": dish.id, "conflicting_allergens": conflicts, **extra})


def check_dish_for_user(db: Session, user: User, dish: Dish, now: datetime,
                        diners: list[Diner] | None = None) -> None:
    """Raise PolicyError if this dish may not go into `user`'s cart right now. In a group cart every member's
    diet and allergens are checked."""
    for d in diners if diners is not None else cart_diners(db, user):
        check_dish_restrictions(d.user, dish, d.allergens, d.label)
    if not dish.available:
        raise PolicyError(ErrorCode.DISH_UNAVAILABLE, f"{dish.name} ({dish.id}) is currently unavailable.",
                          {"dish_id": dish.id})
    open_now, reason = is_restaurant_open(dish.restaurant, now, get_settings().enforce_open_hours)
    if not open_now:
        raise PolicyError(ErrorCode.RESTAURANT_CLOSED,
                          f"{dish.restaurant.name} ({dish.restaurant.id}) is not taking orders right now.",
                          {"restaurant_id": dish.restaurant.id, "closed_reason": reason,
                           "open_hours": dish.restaurant.open_hours})


def _load_dish(db: Session, dish_id: str) -> Dish:
    dish = db.get(Dish, _norm_id(dish_id))
    if dish is None:
        raise PolicyError(ErrorCode.NOT_FOUND, f"Dish {dish_id!r} not found", {"dish_id": dish_id})
    return dish


def _check_qty(qty: int) -> None:
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1 or qty > MAX_QUANTITY:
        raise PolicyError(ErrorCode.INVALID_QUANTITY, f"Quantity must be between 1 and {MAX_QUANTITY}.",
                          {"quantity": qty, "max": MAX_QUANTITY})


@dataclass
class _Line:
    dish: Dish
    quantity: int


def _lines(cart: Cart) -> dict[str, _Line]:
    return {i.dish_id: _Line(i.dish, i.quantity) for i in cart.items}


def _total(lines: dict[str, _Line]) -> int:
    return sum(line.dish.price_inr * line.quantity for line in lines.values())


def _validate_proposed(cart: Cart, lines: dict[str, _Line], cap: int | None) -> None:
    restaurants = {line.dish.restaurant_id for line in lines.values()}
    if len(restaurants) > 1:
        raise PolicyError(ErrorCode.MULTI_RESTAURANT_CART,
                          "A cart can only contain dishes from one restaurant. Remove the current items first.",
                          {"restaurants": sorted(restaurants), "cart_restaurant_id": cart.restaurant_id})
    total = _total(lines)
    if cap is not None and total > cap:
        raise PolicyError(ErrorCode.BUDGET_EXCEEDED,
                          f"This would make the cart total ₹{total}, above your limit of ₹{cap}.",
                          {"proposed_total_inr": total, "max_total_inr": cap, "current_total_inr": _total(_lines(cart))})


def _apply(db: Session, cart: Cart, lines: dict[str, _Line], cap: int | None) -> None:
    existing = {i.dish_id: i for i in cart.items}
    for dish_id, item in existing.items():
        if dish_id not in lines:
            cart.items.remove(item)
            db.delete(item)
    for dish_id, line in lines.items():
        if dish_id in existing:
            existing[dish_id].quantity = line.quantity
        else:
            cart.items.append(CartItem(dish_id=dish_id, quantity=line.quantity))
    cart.restaurant_id = next(iter(lines.values())).dish.restaurant_id if lines else None
    cart.max_total_inr = cap
    cart.version += 1
    db.flush()


def add_item(db: Session, user: User, dish_id: str, quantity: int = 1, max_total_inr: int | None = None,
             now: datetime | None = None) -> Cart:
    """Add `quantity` of a dish (incrementing an existing line). `max_total_inr` sets the hard cap."""
    now = now or datetime.now(UTC)
    _check_qty(quantity)
    if max_total_inr is not None and max_total_inr <= 0:
        raise PolicyError(ErrorCode.VALIDATION_ERROR, "max_total_inr must be positive")
    cart = get_cart(db, user, lock=True)
    dish = _load_dish(db, dish_id)
    check_dish_for_user(db, user, dish, now)
    lines = _lines(cart)
    new_qty = (lines[dish.id].quantity if dish.id in lines else 0) + quantity
    _check_qty(new_qty)
    lines[dish.id] = _Line(dish, new_qty)
    cap = max_total_inr if max_total_inr is not None else cart.max_total_inr
    _validate_proposed(cart, lines, cap)
    _apply(db, cart, lines, cap)
    return cart


def update_item(db: Session, user: User, dish_id: str, quantity: int, now: datetime | None = None) -> Cart:
    """Set a line's quantity. 0 removes the line."""
    now = now or datetime.now(UTC)
    cart = get_cart(db, user, lock=True)
    lines = _lines(cart)
    did = _norm_id(dish_id)
    if did not in lines:
        raise PolicyError(ErrorCode.NOT_FOUND, f"Dish {dish_id!r} is not in your cart", {"dish_id": dish_id})
    if quantity == 0:
        del lines[did]
    else:
        _check_qty(quantity)
        check_dish_for_user(db, user, lines[did].dish, now)
        lines[did] = _Line(lines[did].dish, quantity)
    _validate_proposed(cart, lines, cart.max_total_inr)
    _apply(db, cart, lines, cart.max_total_inr)
    return cart


def remove_item(db: Session, user: User, dish_id: str) -> Cart:
    cart = get_cart(db, user, lock=True)
    lines = _lines(cart)
    did = _norm_id(dish_id)
    if did not in lines:
        raise PolicyError(ErrorCode.NOT_FOUND, f"Dish {dish_id!r} is not in your cart", {"dish_id": dish_id})
    del lines[did]
    _apply(db, cart, lines, cart.max_total_inr)
    return cart


def replace_item(db: Session, user: User, old_dish_id: str, new_dish_id: str, quantity: int | None = None,
                 now: datetime | None = None) -> Cart:
    """Atomically swap one line for another dish. On any failure the cart is unchanged."""
    now = now or datetime.now(UTC)
    cart = get_cart(db, user, lock=True)
    lines = _lines(cart)
    old = _norm_id(old_dish_id)
    if old not in lines:
        raise PolicyError(ErrorCode.NOT_FOUND, f"Dish {old_dish_id!r} is not in your cart", {"dish_id": old_dish_id})
    qty = quantity if quantity is not None else lines[old].quantity
    _check_qty(qty)
    new = _load_dish(db, new_dish_id)
    check_dish_for_user(db, user, new, now)
    del lines[old]
    prev = lines[new.id].quantity if new.id in lines else 0
    _check_qty(prev + qty)
    lines[new.id] = _Line(new, prev + qty)
    _validate_proposed(cart, lines, cart.max_total_inr)
    _apply(db, cart, lines, cart.max_total_inr)
    return cart


def set_max_total(db: Session, user: User, max_total_inr: int | None) -> Cart:
    """Set (or clear with None) the hard cap. Rejected if the current cart already exceeds it."""
    if max_total_inr is not None and max_total_inr <= 0:
        raise PolicyError(ErrorCode.VALIDATION_ERROR, "max_total_inr must be positive")
    cart = get_cart(db, user, lock=True)
    lines = _lines(cart)
    _validate_proposed(cart, lines, max_total_inr)
    _apply(db, cart, lines, max_total_inr)
    return cart


def clear_cart(db: Session, user: User) -> Cart:
    cart = get_cart(db, user, lock=True)
    _apply(db, cart, {}, None)
    return cart


def compute_eta(user: User, restaurant: Restaurant, dishes: list[Dish]) -> int:
    lat, lng = user_location(user.profile)
    dist = haversine_km(lat, lng, restaurant.lat, restaurant.lng)
    return eta_minutes([d.prep_minutes for d in dishes], dist, get_settings().rider_speed_kmh)


def cart_problems(db: Session, user: User, cart: Cart, now: datetime) -> list[dict[str, Any]]:
    """Hard-rule problems with the current cart contents (e.g. after a profile change or closure)."""
    problems: list[dict[str, Any]] = []
    diners = cart_diners(db, user)
    for item in cart.items:
        try:
            check_dish_for_user(db, user, item.dish, now, diners)
        except PolicyError as e:
            problems.append({"code": e.code.value, "message": e.message, "dish_id": item.dish_id, **e.details})
    total = _total(_lines(cart))
    if cart.max_total_inr is not None and total > cart.max_total_inr:
        problems.append({"code": ErrorCode.BUDGET_EXCEEDED.value, "dish_id": None,
                         "message": f"Cart total ₹{total} exceeds your limit of ₹{cart.max_total_inr}."})
    return problems


def view_cart(db: Session, user: User, cart: Cart | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    cart = cart or get_cart(db, user)
    items = []
    for i in cart.items:
        d = i.dish
        items.append({
            "dish_id": d.id, "name": d.name, "unit_price_inr": d.price_inr, "quantity": i.quantity,
            "line_total_inr": d.price_inr * i.quantity, "veg_type": d.veg_type, "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level, "allergens": d.allergens, "prep_minutes": d.prep_minutes,
        })
    total = sum(i["line_total_inr"] for i in items)
    restaurant = None
    eta = None
    if cart.items:
        r = cart.items[0].dish.restaurant
        open_now, reason = is_restaurant_open(r, now, get_settings().enforce_open_hours)
        restaurant = {"restaurant_id": r.id, "name": r.name, "city": r.city, "is_open_now": open_now,
                      "closed_reason": reason}
        eta = compute_eta(user, r, [i.dish for i in cart.items])
    problems = cart_problems(db, user, cart, now)
    warnings = list(problems)
    default_budget = user.profile.default_budget_inr
    if default_budget is not None and total > default_budget:
        warnings.append({"code": "EXCEEDS_DEFAULT_BUDGET", "dish_id": None,
                         "message": f"Total ₹{total} is above your usual budget of ₹{default_budget}."})
    group = open_group(db, user.id)
    return {
        "cart_id": cart.id,
        "version": cart.version,
        "restaurant": restaurant,
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "subtotal_inr": total,
        "delivery_fee_inr": 0,
        "taxes_inr": 0,
        "total_inr": total,
        "eta_minutes": eta,
        "max_total_inr": cart.max_total_inr,
        "default_budget_inr": default_budget,
        "requires_high_value_approval": requires_high_value(total, get_settings().high_value_threshold_inr),
        "valid": not problems,
        "warnings": warnings,
        # Set while this cart is a group order: every member's diet and allergens apply to every item.
        "group": {"invite_code": group.invite_code, "member_count": 1 + len(group.members)} if group else None,
    }
