"""Order views (lifecycle logic is added in Task 7)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.models import Order, Restaurant

CANCELABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})
TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})


def order_view(db: Session, order: Order, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    restaurant = db.get(Restaurant, order.restaurant_id)
    return {
        "order_id": order.id,
        "status": order.status,
        "restaurant": {"restaurant_id": restaurant.id, "name": restaurant.name, "city": restaurant.city},
        "items": [
            {"dish_id": i.dish_id, "name": i.dish_name, "unit_price_inr": i.unit_price_inr, "quantity": i.quantity,
             "line_total_inr": i.unit_price_inr * i.quantity, "veg_type": i.veg_type, "allergens": i.allergens}
            for i in order.items
        ],
        "total_inr": order.total_inr,
        "eta_minutes": order.eta_minutes,
        "placed_at": order.placed_at.isoformat(),
        "estimated_delivery_at": (order.placed_at + timedelta(minutes=order.eta_minutes)).isoformat(),
        "delivery": {"city": order.delivery_city, "address": order.delivery_address},
        "cancelable": order.status in CANCELABLE_STATUSES,
        "timeline": [{"status": e.new_status, "at": e.at.isoformat()} for e in order.events],
    }
