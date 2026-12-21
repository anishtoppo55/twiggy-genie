from datetime import UTC, datetime, timedelta

import pytest

from app.db import session_scope
from app.models import Order, User
from app.policy import PolicyError
from app.services import cart as cart_svc
from app.services import checkout, orders

T0 = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)  # 12:30 IST
STEP = 30


def call(uid, fn, *args, **kwargs):
    with session_scope() as s:
        return fn(s, s.get(User, uid), *args, **kwargs)


def err(uid, fn, *args, **kwargs) -> PolicyError:
    with pytest.raises(PolicyError) as e:
        call(uid, fn, *args, **kwargs)
    return e.value


def placed_order(make_user, at=T0):
    uid, token = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 1, now=at)
    p = call(uid, checkout.preview_order, now=at)
    o = call(uid, checkout.place_order, p["confirmation_id"], now=at)
    return uid, token, o["order_id"]


@pytest.mark.parametrize(
    ("offset", "status"),
    [(0, "PLACED"), (29, "PLACED"), (30, "ACCEPTED"), (61, "PREPARING"), (95, "OUT_FOR_DELIVERY"),
     (120, "DELIVERED"), (10_000, "DELIVERED")],
)
def test_derived_status(offset, status):
    assert orders.derived_status(T0, T0 + timedelta(seconds=offset), STEP) == status


def test_track_progression_writes_events(make_user):
    uid, _, oid = placed_order(make_user)
    o = call(uid, orders.track_order, oid, now=T0 + timedelta(seconds=65))
    assert o["status"] == "PREPARING"
    assert [e["status"] for e in o["timeline"]] == ["PLACED", "ACCEPTED", "PREPARING"]
    assert o["timeline"][1]["at"] == (T0 + timedelta(seconds=30)).isoformat()
    o = call(uid, orders.track_order, oid, now=T0 + timedelta(seconds=500))
    assert o["status"] == "DELIVERED"
    assert [e["status"] for e in o["timeline"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY",
                                                    "DELIVERED"]
    assert o["cancelable"] is False


def test_status_never_goes_backwards(make_user):
    uid, _, oid = placed_order(make_user)
    call(uid, orders.track_order, oid, now=T0 + timedelta(seconds=95))
    o = call(uid, orders.track_order, oid, now=T0 + timedelta(seconds=10))  # clock skew
    assert o["status"] == "OUT_FOR_DELIVERY"


def test_cancel_when_placed_then_terminal(make_user):
    uid, _, oid = placed_order(make_user)
    o = call(uid, orders.cancel_order, oid, now=T0 + timedelta(seconds=10))
    assert o["status"] == "CANCELLED" and o["cancelable"] is False
    o = call(uid, orders.track_order, oid, now=T0 + timedelta(seconds=1000))
    assert o["status"] == "CANCELLED"
    assert [e["status"] for e in o["timeline"]] == ["PLACED", "CANCELLED"]
    again = call(uid, orders.cancel_order, oid, now=T0 + timedelta(seconds=20))
    assert again["status"] == "CANCELLED" and again["already_cancelled"] is True


def test_cancel_when_accepted(make_user):
    uid, _, oid = placed_order(make_user)
    assert call(uid, orders.cancel_order, oid, now=T0 + timedelta(seconds=45))["status"] == "CANCELLED"


def test_cancel_while_preparing_not_cancelable(make_user):
    uid, _, oid = placed_order(make_user)
    e = err(uid, orders.cancel_order, oid, now=T0 + timedelta(seconds=65))
    assert e.code == "NOT_CANCELABLE" and e.details["status"] == "PREPARING"
    with session_scope() as s:
        assert s.get(Order, oid).status != "CANCELLED"


def test_cancel_after_delivery_not_cancelable(make_user):
    uid, _, oid = placed_order(make_user)
    assert err(uid, orders.cancel_order, oid, now=T0 + timedelta(seconds=999)).code == "NOT_CANCELABLE"


def test_cross_user_not_found(make_user):
    _, _, oid = placed_order(make_user)
    other, _ = make_user()
    e1 = err(other, orders.track_order, oid, now=T0)
    e2 = err(other, orders.cancel_order, oid, now=T0)
    assert e1.code == e2.code == "NOT_FOUND"
    assert "D0001" not in repr(e1.details) and "Mysore" not in e1.message


@pytest.mark.parametrize("bad", ["", "nope", "00000000-0000-0000-0000-000000000000", "'; DROP TABLE orders;--"])
def test_unknown_order_not_found(make_user, bad):
    uid, _ = make_user()
    assert err(uid, orders.track_order, bad).code == "NOT_FOUND"


def test_list_orders_and_latest_active(make_user):
    uid, _, oid = placed_order(make_user)
    lst = call(uid, orders.list_orders, now=T0 + timedelta(seconds=5))
    assert [o["order_id"] for o in lst["orders"]] == [oid]
    assert lst["active_order_ids"] == [oid]


def test_advance_active_orders(make_user):
    uid, _, oid = placed_order(make_user, at=datetime.now(UTC) - timedelta(seconds=45))
    with session_scope() as s:
        n = orders.advance_active_orders(s)
    assert n >= 1
    with session_scope() as s:
        assert s.get(Order, oid).status == "ACCEPTED"


def test_rest_track_and_cancel(client, make_user):
    uid, token, oid = placed_order(make_user, at=datetime.now(UTC))
    h = {"Authorization": f"Bearer {token}"}
    r = client.get(f"/api/orders/{oid}", headers=h)
    assert r.status_code == 200 and r.json()["order"]["status"] == "PLACED"
    assert client.get("/api/orders", headers=h).json()["orders"][0]["order_id"] == oid
    r = client.post(f"/api/orders/{oid}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["order"]["status"] == "CANCELLED"
    _, other = make_user()
    assert client.get(f"/api/orders/{oid}", headers={"Authorization": f"Bearer {other}"}).status_code == 404
