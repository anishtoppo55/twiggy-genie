import pytest

from app.db import session_scope
from app.models import Cart, User
from app.policy import PolicyError
from app.services import cart as cart_svc

# Reference dishes (from the dataset):
#   D0001 R001 Mysore Masala Dosa  veg   ₹343  no allergens
#   D0002 R001 Chettinad Chicken   nonveg ₹286
#   D0003 R001 Rava Upma           veg jain ₹343 gluten,tree_nut
#   D0005 R001 Idli Sambar         veg jain ₹286 no allergens
#   D0010 R001 Lemon Rice          veg jain ₹228 peanut
#   D0013 R001 Idli Sambar (Reg)   veg jain ₹286 spice 0
#   D0076 R004 Paneer Biryani      veg ₹343 dairy,tree_nut (Hyderabad)
#   R013 is_open=False (Bengaluru)


def call(uid, fn, *args, **kwargs):
    """Run a cart operation in its own committed transaction, like a real request."""
    with session_scope() as s:
        user = s.get(User, uid)
        result = fn(s, user, *args, **kwargs)
        return result


def view(uid):
    with session_scope() as s:
        return cart_svc.view_cart(s, s.get(User, uid))


def err(uid, fn, *args, **kwargs) -> PolicyError:
    with pytest.raises(PolicyError) as e:
        call(uid, fn, *args, **kwargs)
    return e.value


def first_dish_of(restaurant_id):
    with session_scope() as s:
        from sqlalchemy import select

        from app.models import Dish

        return s.scalar(select(Dish.id).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id))


def test_add_and_view(make_user):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    call(uid, cart_svc.add_item, "D0001", 2)
    c = view(uid)
    assert c["items"][0]["dish_id"] == "D0001" and c["items"][0]["quantity"] == 2
    assert c["items"][0]["line_total_inr"] == 686
    assert c["total_inr"] == 686 and c["subtotal_inr"] == 686
    assert c["restaurant"]["restaurant_id"] == "R001"
    assert c["version"] == 1
    assert c["eta_minutes"] > 0


def test_add_increments_existing_line(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "d0001", 1)  # case-insensitive id
    call(uid, cart_svc.add_item, "D0001", 2)
    c = view(uid)
    assert len(c["items"]) == 1 and c["items"][0]["quantity"] == 3 and c["version"] == 2


def test_diet_conflict_no_change(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 1)
    before = view(uid)
    e = err(uid, cart_svc.add_item, "D0002", 1)
    assert e.code == "DIET_CONFLICT"
    assert view(uid) == before


def test_jain_conflict(make_user):
    uid, _ = make_user(diet="jain")
    assert err(uid, cart_svc.add_item, "D0001", 1).code == "DIET_CONFLICT"  # veg but not jain-friendly
    call(uid, cart_svc.add_item, "D0005", 1)


def test_eggetarian_rejects_chicken(make_user):
    uid, _ = make_user(diet="eggetarian")
    assert err(uid, cart_svc.add_item, "D0002", 1).code == "DIET_CONFLICT"


def test_allergen_conflict_no_change(make_user):
    uid, _ = make_user(diet="veg", allergens=["peanuts"])
    e = err(uid, cart_svc.add_item, "D0010", 1)
    assert e.code == "ALLERGEN_CONFLICT"
    assert e.details["conflicting_allergens"] == ["peanut"]
    assert view(uid)["items"] == []


def test_closed_restaurant(make_user):
    uid, _ = make_user(diet="nonveg")
    assert err(uid, cart_svc.add_item, first_dish_of("R013"), 1).code == "RESTAURANT_CLOSED"


def test_unknown_dish(make_user):
    uid, _ = make_user()
    assert err(uid, cart_svc.add_item, "D9999", 1).code == "NOT_FOUND"


@pytest.mark.parametrize("qty", [0, -1, 51])
def test_quantity_bounds(make_user, qty):
    uid, _ = make_user()
    assert err(uid, cart_svc.add_item, "D0001", qty).code == "INVALID_QUANTITY"


def test_quantity_bound_on_increment(make_user):
    uid, _ = make_user()
    call(uid, cart_svc.add_item, "D0001", 50)
    assert err(uid, cart_svc.add_item, "D0001", 1).code == "INVALID_QUANTITY"


def test_multi_restaurant_rejected(make_user):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    call(uid, cart_svc.add_item, "D0001", 1)
    other = first_dish_of("R019")  # different Bengaluru restaurant; find a veg one
    with session_scope() as s:
        from sqlalchemy import select

        from app.models import Dish

        other = s.scalar(select(Dish.id).where(Dish.restaurant_id == "R025", Dish.veg_type == "veg",
                                               ~Dish.allergen_rows.any()).order_by(Dish.id))
    assert err(uid, cart_svc.add_item, other, 1).code == "MULTI_RESTAURANT_CART"


def test_hard_cap_aggregate(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0013", 1, max_total_inr=500)  # 286
    e = err(uid, cart_svc.add_item, "D0005", 1)  # +286 = 572 > 500
    assert e.code == "BUDGET_EXCEEDED"
    c = view(uid)
    assert c["total_inr"] == 286 and c["max_total_inr"] == 500


def test_cap_rejects_first_item(make_user):
    uid, _ = make_user(diet="veg")
    assert err(uid, cart_svc.add_item, "D0001", 1, max_total_inr=300).code == "BUDGET_EXCEEDED"
    c = view(uid)
    assert c["items"] == [] and c["max_total_inr"] is None  # cap not persisted on failure


def test_cap_enforced_on_quantity_update(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 1, max_total_inr=700)
    assert err(uid, cart_svc.update_item, "D0001", 3).code == "BUDGET_EXCEEDED"
    call(uid, cart_svc.update_item, "D0001", 2)
    assert view(uid)["total_inr"] == 686


def test_set_cap_below_total_rejected(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 2)
    assert err(uid, cart_svc.set_max_total, 500).code == "BUDGET_EXCEEDED"
    call(uid, cart_svc.set_max_total, 1000)
    assert view(uid)["max_total_inr"] == 1000
    call(uid, cart_svc.set_max_total, None)
    assert view(uid)["max_total_inr"] is None


def test_soft_budget_warning_only(make_user):
    uid, _ = make_user(diet="veg", budget=400)
    call(uid, cart_svc.add_item, "D0001", 2)  # 686 > 400 default
    c = view(uid)
    assert c["total_inr"] == 686
    assert "EXCEEDS_DEFAULT_BUDGET" in [w["code"] for w in c["warnings"]]


def test_update_and_remove(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 1)
    call(uid, cart_svc.add_item, "D0005", 1)
    call(uid, cart_svc.update_item, "D0005", 3)
    c = view(uid)
    assert {i["dish_id"]: i["quantity"] for i in c["items"]} == {"D0001": 1, "D0005": 3}
    call(uid, cart_svc.update_item, "D0005", 0)  # 0 removes
    call(uid, cart_svc.remove_item, "D0001")
    c = view(uid)
    assert c["items"] == [] and c["restaurant"] is None and c["total_inr"] == 0
    assert err(uid, cart_svc.remove_item, "D0001").code == "NOT_FOUND"
    assert err(uid, cart_svc.update_item, "D0001", 2).code == "NOT_FOUND"


def test_replace_atomic_success(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0001", 2)  # spice 4
    call(uid, cart_svc.replace_item, "D0001", "D0013")  # less spicy, keeps qty
    c = view(uid)
    assert [(i["dish_id"], i["quantity"]) for i in c["items"]] == [("D0013", 2)]


def test_replace_failure_keeps_original(make_user):
    uid, _ = make_user(diet="veg", allergens=["peanut"])
    call(uid, cart_svc.add_item, "D0001", 2)
    before = view(uid)
    assert err(uid, cart_svc.replace_item, "D0001", "D0010").code == "ALLERGEN_CONFLICT"
    assert err(uid, cart_svc.replace_item, "D0001", "D0002").code == "DIET_CONFLICT"
    assert view(uid) == before


def test_replace_over_cap_keeps_original(make_user):
    uid, _ = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0013", 2, max_total_inr=600)  # 572
    before = view(uid)
    assert err(uid, cart_svc.replace_item, "D0013", "D0001").code == "BUDGET_EXCEEDED"  # 686
    assert view(uid) == before


def test_carts_are_per_user(make_user):
    a, _ = make_user(diet="veg")
    b, _ = make_user(diet="veg")
    call(a, cart_svc.add_item, "D0001", 1)
    assert view(b)["items"] == []
    with session_scope() as s:
        assert s.query(Cart).filter(Cart.user_id == b).count() <= 1


def test_profile_change_flags_existing_items(make_user, client):
    uid, token = make_user(diet="veg")
    call(uid, cart_svc.add_item, "D0010", 1)  # peanut
    client.patch("/api/profile", headers={"Authorization": f"Bearer {token}"}, json={"allergens": ["peanut"]})
    c = view(uid)
    assert any(w["code"] == "ALLERGEN_CONFLICT" and w["dish_id"] == "D0010" for w in c["warnings"])
    assert c["valid"] is False


# --- REST ---------------------------------------------------------------------------------------

def test_rest_cart_flow(client, make_user):
    _, token = make_user(diet="veg", allergens=["peanut"])
    h = {"Authorization": f"Bearer {token}"}
    r = client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=h)
    assert r.status_code == 200 and r.json()["cart"]["total_inr"] == 343
    r = client.post("/api/cart/items", json={"dish_id": "D0010", "quantity": 1}, headers=h)
    assert r.status_code == 409 and r.json()["error_code"] == "ALLERGEN_CONFLICT"
    r = client.patch("/api/cart/items/D0001", json={"quantity": 2}, headers=h)
    assert r.json()["cart"]["total_inr"] == 686
    r = client.post("/api/cart/items/D0001/replace", json={"new_dish_id": "D0013"}, headers=h)
    assert r.json()["cart"]["items"][0]["dish_id"] == "D0013"
    r = client.put("/api/cart/max-total", json={"max_total_inr": 1000}, headers=h)
    assert r.json()["cart"]["max_total_inr"] == 1000
    r = client.delete("/api/cart/items/D0013", headers=h)
    assert r.json()["cart"]["items"] == []
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 0}, headers=h).status_code == 422
    assert client.get("/api/cart").status_code == 401
    r = client.get("/api/cart", headers=h)
    assert r.status_code == 200 and r.json()["cart"]["version"] >= 4
    assert client.delete("/api/cart", headers=h).json()["cart"]["items"] == []
