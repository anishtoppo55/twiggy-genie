"""Preference memory (Task 17): past orders boost ranking but never change which dishes are eligible."""

from datetime import UTC, datetime

from app.db import session_scope
from app.models import Dish, Restaurant, User
from app.services import cart as cart_svc
from app.services import checkout, orders
from app.services.preferences import derive_preferences
from app.services.search import SearchFilters, search

NOON_IST = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)  # 12:00 IST
ALL = {"limit": 20, "dishes_per_restaurant": 25}


def call(uid, fn, *args, **kwargs):
    with session_scope() as s:
        return fn(s, s.get(User, uid), *args, **kwargs)


def place(uid, dish_id, qty=1):
    call(uid, cart_svc.add_item, dish_id, qty, now=NOON_IST)
    p = call(uid, checkout.preview_order, now=NOON_IST)
    return call(uid, checkout.place_order, p["confirmation_id"], now=NOON_IST)["order_id"]


def run(uid, **filters):
    return call(uid, search, SearchFilters(**{**ALL, **filters}), now=NOON_IST)


def eligible(res):
    """Everything the search made eligible: restaurant -> (eligible count, dish IDs)."""
    return {r["restaurant_id"]: (r["eligible_dish_count"], frozenset(d["dish_id"] for d in r["dishes"]))
            for r in res["restaurants"]}


def eligible_everywhere(uid, db, city="Bengaluru", **filters):
    """Eligibility across the whole city, one cuisine at a time so no result hits the restaurant limit."""
    cuisines = db.scalars(db.query(Restaurant.cuisine).where(Restaurant.city == city).distinct().statement).all()
    out = {}
    for c in cuisines:
        res = run(uid, cuisine=c, **filters)
        assert res["restaurant_count"] < ALL["limit"]
        out.update(eligible(res))
    return out


def order_ids(res):
    return [r["restaurant_id"] for r in res["restaurants"]]


def last_open_restaurant_dish(res):
    """The lowest-ranked open restaurant (with a different cuisine from the top one) and its top dish."""
    top_cuisine = res["restaurants"][0]["cuisine"]
    for r in reversed(res["restaurants"]):
        if r["is_open_now"] and r["cuisine"] != top_cuisine:
            return r, r["dishes"][0]
    raise AssertionError("no suitable restaurant")


def test_no_history_means_no_preferences(make_user):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    assert run(uid)["preferences"] is None


def test_derived_preferences_from_orders(make_user, db):
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    before = run(uid)
    rest, dish = last_open_restaurant_dish(before)
    place(uid, dish["dish_id"], qty=2)
    place(uid, dish["dish_id"])
    prefs = derive_preferences(db, uid)
    assert prefs.order_count == 2
    assert prefs.cuisines[0] == rest["cuisine"]
    assert prefs.spice_level == dish["spice_level"]
    assert prefs.typical_price_inr == dish["price_inr"]
    assert run(uid)["preferences"] == {"based_on_orders": 2, "cuisines": [rest["cuisine"]],
                                       "spice_level": dish["spice_level"], "typical_price_inr": dish["price_inr"]}


def test_preferences_boost_ranking_without_changing_eligibility(make_user, db):
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    before = run(uid)
    eligible_before = eligible_everywhere(uid, db)
    rest, dish = last_open_restaurant_dish(before)
    place(uid, dish["dish_id"])
    place(uid, dish["dish_id"])
    after = run(uid)
    assert after["preferences"]["cuisines"] == [rest["cuisine"]]
    # Same eligible restaurants, dish counts and dish IDs: only the order differs.
    assert eligible_everywhere(uid, db) == eligible_before
    assert after["restaurant_count"] == before["restaurant_count"]
    assert order_ids(after) != order_ids(before)
    assert order_ids(after).index(rest["restaurant_id"]) < order_ids(before).index(rest["restaurant_id"])
    # The preferred cuisine's open restaurants now come first.
    open_after = [r for r in after["restaurants"] if r["is_open_now"]]
    assert open_after[0]["cuisine"] == rest["cuisine"]
    # Hard restrictions still hold everywhere.
    for r in after["restaurants"]:
        for d in r["dishes"]:
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]


def test_preferences_never_widen_profile_or_request_filters(make_user, db):
    """History from nonveg orders can't bring nonveg dishes into a veg-narrowed or filtered search."""
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    nonveg = db.scalars(
        db.query(Dish.id).join(Restaurant).where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True),
                                                 Dish.veg_type == "nonveg", Dish.available.is_(True))
        .order_by(Dish.id).limit(1).statement
    ).one()
    place(uid, nonveg)
    filters = {"diet": "veg", "max_price": 250, "max_spice": 2}
    res = run(uid, **filters)
    assert res["preferences"] is not None
    for r in res["restaurants"]:
        for d in r["dishes"]:
            assert d["veg_type"] == "veg" and d["price_inr"] <= 250 and d["spice_level"] <= 2
    fresh, _ = make_user(diet="nonveg", city="Bengaluru")
    assert eligible_everywhere(fresh, db, **filters) == eligible_everywhere(uid, db, **filters)


def test_cancelled_orders_are_ignored(make_user, db):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    rest, dish = last_open_restaurant_dish(run(uid))
    oid = place(uid, dish["dish_id"])
    call(uid, orders.cancel_order, oid, now=NOON_IST)
    assert derive_preferences(db, uid) is None
    assert run(uid)["preferences"] is None
