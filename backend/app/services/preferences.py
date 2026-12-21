"""Preference memory derived from the user's past orders (cuisine, spice level, typical price).

Preferences are a SOFT ranking signal only. They never add or remove a dish or restaurant from search
results: eligibility (diet, allergens, availability, filters) is decided before ranking and is unaffected.
"""

from dataclasses import dataclass
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Dish, Order, OrderItem, Restaurant

HISTORY_ORDERS = 20  # most recent non-cancelled orders considered
TOP_CUISINES = 2
SPICE_TOLERANCE = 1  # a dish matches the spice preference within ±1 level
PRICE_TOLERANCE = 0.3  # a dish matches the price preference within ±30% of the typical price...
PRICE_TOLERANCE_MIN_INR = 50  # ...or ±₹50, whichever is larger


@dataclass(frozen=True)
class Preferences:
    order_count: int
    cuisines: tuple[str, ...]
    spice_level: int
    typical_price_inr: int

    def cuisine_score(self, cuisine: str) -> int:
        return 1 if cuisine.lower() in {c.lower() for c in self.cuisines} else 0

    def dish_score(self, dish: Dish) -> int:
        score = 1 if abs(dish.spice_level - self.spice_level) <= SPICE_TOLERANCE else 0
        tolerance = max(PRICE_TOLERANCE_MIN_INR, PRICE_TOLERANCE * self.typical_price_inr)
        if abs(dish.price_inr - self.typical_price_inr) <= tolerance:
            score += 1
        return score

    def view(self) -> dict:
        return {"based_on_orders": self.order_count, "cuisines": list(self.cuisines),
                "spice_level": self.spice_level, "typical_price_inr": self.typical_price_inr}


def derive_preferences(db: Session, user_id: str) -> Preferences | None:
    """Preferences from the user's recent non-cancelled orders, or None without history."""
    recent = (select(Order.id).where(Order.user_id == user_id, Order.status != "CANCELLED")
              .order_by(Order.placed_at.desc()).limit(HISTORY_ORDERS).subquery())
    rows = db.execute(
        select(Order.id, Restaurant.cuisine, OrderItem.unit_price_inr, OrderItem.quantity, Dish.spice_level)
        .join(recent, recent.c.id == Order.id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Dish, Dish.id == OrderItem.dish_id)
    ).all()
    if not rows:
        return None

    cuisine_orders: dict[str, set[str]] = {}
    prices: list[int] = []
    spice_total = qty_total = 0
    for order_id, cuisine, price, qty, spice in rows:
        cuisine_orders.setdefault(cuisine, set()).add(order_id)
        prices.extend([price] * qty)
        spice_total += spice * qty
        qty_total += qty
    ranked = sorted(cuisine_orders.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return Preferences(
        order_count=len({r[0] for r in rows}),
        cuisines=tuple(c for c, _ in ranked[:TOP_CUISINES]),
        spice_level=round(spice_total / qty_total),
        typical_price_inr=round(median(prices)),
    )
