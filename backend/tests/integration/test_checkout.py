import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Dish, Order, OrderConfirmation, Restaurant, User
from app.policy import PolicyError
from app.services import cart as cart_svc
from app.services import checkout


def call(uid, fn, *args, **kwargs):
    with session_scope() as s:
        return fn(s, s.get(User, uid), *args, **kwargs)


def err(uid, fn, *args, **kwargs) -> PolicyError:
    with pytest.raises(PolicyError) as e:
        call(uid, fn, *args, **kwargs)
    return e.value


def order_count(uid) -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == uid))


def ready(make_user, qty=1, dish="D0001", **profile):
    uid, token = make_user(**({"diet": "veg"} | profile))
    call(uid, cart_svc.add_item, dish, qty)
    return uid, token


def test_preview_contents(make_user):
    uid, _ = ready(make_user, qty=2, budget=500)
    p = call(uid, checkout.preview_order)
    assert p["confirmation_id"] and len(p["confirmation_id"]) >= 40
    assert p["total_inr"] == 686
    assert [(i["dish_id"], i["quantity"], i["unit_price_inr"]) for i in p["items"]] == [("D0001", 2, 343)]
    assert p["eta_minutes"] > 0 and p["expires_in_seconds"] == 300
    assert p["requires_high_value_approval"] is False
    assert "EXCEEDS_DEFAULT_BUDGET" in [w["code"] for w in p["warnings"]]
    assert p["restaurant"]["restaurant_id"] == "R001"
    # Only the hash is stored.
    with session_scope() as s:
        conf = s.scalar(select(OrderConfirmation).where(OrderConfirmation.user_id == uid))
        assert conf.token_hash != p["confirmation_id"] and len(conf.token_hash) == 64


def test_preview_empty_cart(make_user):
    uid, _ = make_user()
    assert err(uid, checkout.preview_order).code == "CART_EMPTY"


def test_preview_sets_and_enforces_cap(make_user):
    uid, _ = ready(make_user, qty=1)
    assert err(uid, checkout.preview_order, max_total_inr=300).code == "BUDGET_EXCEEDED"
    p = call(uid, checkout.preview_order, max_total_inr=400)
    assert p["max_total_inr"] == 400


def test_happy_path_place(make_user):
    uid, _ = ready(make_user, qty=2)
    p = call(uid, checkout.preview_order)
    o = call(uid, checkout.place_order, p["confirmation_id"])
    assert o["status"] == "PLACED" and o["total_inr"] == 686
    assert [(i["dish_id"], i["quantity"], i["unit_price_inr"]) for i in o["items"]] == [("D0001", 2, 343)]
    assert o["idempotent_replay"] is False
    with session_scope() as s:
        assert cart_svc.view_cart(s, s.get(User, uid))["items"] == []
    assert order_count(uid) == 1


@pytest.mark.parametrize("bad", ["", "   ", "not-a-real-confirmation", "x" * 43])
def test_missing_or_fabricated_id(make_user, bad):
    uid, _ = ready(make_user)
    assert err(uid, checkout.place_order, bad).code == "CONFIRMATION_INVALID"
    assert order_count(uid) == 0


def test_expired_id(make_user):
    uid, _ = ready(make_user)
    past = datetime.now(UTC) - timedelta(minutes=10)
    p = call(uid, checkout.preview_order, now=past)
    assert err(uid, checkout.place_order, p["confirmation_id"]).code == "CONFIRMATION_EXPIRED"
    assert order_count(uid) == 0


def test_other_users_confirmation(make_user):
    a, _ = ready(make_user)
    b, _ = ready(make_user)
    p = call(a, checkout.preview_order)
    e = err(b, checkout.place_order, p["confirmation_id"])
    assert e.code == "CONFIRMATION_INVALID"
    assert "D0001" not in repr(e.details)  # no disclosure
    assert order_count(a) == 0 and order_count(b) == 0
    # The owner can still use it.
    call(a, checkout.place_order, p["confirmation_id"])


def test_cart_changed_after_preview(make_user):
    uid, _ = ready(make_user)
    p = call(uid, checkout.preview_order)
    call(uid, cart_svc.update_item, "D0001", 2)
    assert err(uid, checkout.place_order, p["confirmation_id"]).code == "CART_CHANGED"
    assert order_count(uid) == 0
    p2 = call(uid, checkout.preview_order)
    assert call(uid, checkout.place_order, p2["confirmation_id"])["total_inr"] == 686


def test_price_change_after_preview(make_user):
    uid, _ = ready(make_user, dish="D0005")
    p = call(uid, checkout.preview_order)
    with session_scope() as s:
        s.get(Dish, "D0005").price_inr = 999
    try:
        assert err(uid, checkout.place_order, p["confirmation_id"]).code == "CART_CHANGED"
    finally:
        with session_scope() as s:
            s.get(Dish, "D0005").price_inr = 286


def test_consumed_id_replay_is_idempotent(make_user):
    uid, _ = ready(make_user)
    p = call(uid, checkout.preview_order)
    o1 = call(uid, checkout.place_order, p["confirmation_id"])
    o2 = call(uid, checkout.place_order, p["confirmation_id"])
    assert o2["order_id"] == o1["order_id"] and o2["idempotent_replay"] is True
    assert order_count(uid) == 1


def test_restaurant_closes_after_preview(make_user):
    uid, _ = ready(make_user, dish="D0005")
    p = call(uid, checkout.preview_order)
    with session_scope() as s:
        s.get(Restaurant, "R001").is_open = False
    try:
        assert err(uid, checkout.place_order, p["confirmation_id"]).code == "RESTAURANT_CLOSED"
        assert order_count(uid) == 0
    finally:
        with session_scope() as s:
            s.get(Restaurant, "R001").is_open = True


def test_profile_allergy_added_after_preview(make_user, client):
    uid, token = ready(make_user, dish="D0010")  # peanut
    p = call(uid, checkout.preview_order)
    client.patch("/api/profile", headers={"Authorization": f"Bearer {token}"}, json={"allergens": ["peanut"]})
    assert err(uid, checkout.place_order, p["confirmation_id"]).code == "ALLERGEN_CONFLICT"
    assert order_count(uid) == 0


def test_preview_blocks_invalid_cart(make_user, client):
    uid, token = ready(make_user, dish="D0010")
    client.patch("/api/profile", headers={"Authorization": f"Bearer {token}"}, json={"allergens": ["peanut"]})
    assert err(uid, checkout.preview_order).code == "ALLERGEN_CONFLICT"


def test_high_value_requires_flag(make_user):
    uid, _ = ready(make_user, qty=6)  # 6 x 343 = 2058
    p = call(uid, checkout.preview_order)
    assert p["requires_high_value_approval"] is True and p["total_inr"] == 2058
    assert err(uid, checkout.place_order, p["confirmation_id"]).code == "HIGH_VALUE_APPROVAL_REQUIRED"
    assert order_count(uid) == 0
    o = call(uid, checkout.place_order, p["confirmation_id"], approve_high_value=True)
    assert o["total_inr"] == 2058


def test_exactly_2000_not_high_value(make_user):
    uid, _ = make_user(diet="veg")
    with session_scope() as s:
        s.get(Dish, "D0011").price_inr = 200  # temporarily: 10 x 200 = 2000 exactly
    try:
        call(uid, cart_svc.add_item, "D0011", 10)
        p = call(uid, checkout.preview_order)
        assert p["total_inr"] == 2000 and p["requires_high_value_approval"] is False
        assert call(uid, checkout.place_order, p["confirmation_id"])["total_inr"] == 2000
    finally:
        with session_scope() as s:
            s.get(Dish, "D0011").price_inr = 343


def test_concurrent_place_creates_one_order(make_user):
    uid, _ = ready(make_user)
    p = call(uid, checkout.preview_order)
    results, errors = [], []

    def worker():
        try:
            results.append(call(uid, checkout.place_order, p["confirmation_id"]))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len({r["order_id"] for r in results}) == 1
    assert sum(1 for r in results if not r["idempotent_replay"]) == 1
    assert order_count(uid) == 1


def test_delivery_address_comes_from_profile_only(make_user):
    uid, _ = ready(make_user, address="12 MG Road, Bengaluru")
    p = call(uid, checkout.preview_order)
    o = call(uid, checkout.place_order, p["confirmation_id"])
    assert o["delivery"]["address"] == "12 MG Road, Bengaluru"
    assert "Baker" not in repr(o)


# --- REST ---------------------------------------------------------------------------------------

def test_rest_preview_place_replay(client, make_user):
    _, token = make_user(diet="veg")
    h = {"Authorization": f"Bearer {token}"}
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=h)
    r = client.post("/api/orders/preview", json={}, headers=h)
    assert r.status_code == 200
    cid = r.json()["preview"]["confirmation_id"]
    r = client.post("/api/orders", json={"confirmation_id": "bogus"}, headers=h)
    assert r.status_code == 409 and r.json()["error_code"] == "CONFIRMATION_INVALID"
    r = client.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    assert r.status_code == 201 and r.json()["order"]["status"] == "PLACED"
    r2 = client.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    assert r2.status_code == 200 and r2.json()["order"]["order_id"] == r.json()["order"]["order_id"]
    assert r2.json()["order"]["idempotent_replay"] is True
