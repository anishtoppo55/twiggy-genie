"""Group carts (Task 21): invite code, every member's restrictions on every item, owner-only checkout."""

import httpx
import pytest
from sqlalchemy import func, select

from app.db import session_scope
from app.models import CartGroup, Order, User
from app.policy import PolicyError
from app.services import cart as cart_svc
from app.services import checkout
from app.services import groups as group_svc
from app.services import users as user_svc
from app.services.search import SearchFilters, search
from tests.mcp_helpers import call as mcp_call
from tests.mcp_helpers import eval_token, mcp_client

# R001 (Bengaluru): D0001 veg 343, D0002 nonveg 286, D0003 jain + tree_nut/gluten 343, D0005 jain 286,
# D0008 veg not-jain 286, D0010 jain + peanut 228.


def run(uid, fn, *args, **kwargs):
    with session_scope() as s:
        return fn(s, s.get(User, uid), *args, **kwargs)


def err(uid, fn, *args, **kwargs) -> PolicyError:
    with pytest.raises(PolicyError) as e:
        run(uid, fn, *args, **kwargs)
    return e.value


def cart_of(uid) -> dict:
    return run(uid, cart_svc.view_cart)


def lines(uid) -> list[tuple[str, int]]:
    return [(i["dish_id"], i["quantity"]) for i in cart_of(uid)["items"]]


@pytest.fixture
def group(make_user):
    """Owner (nonveg, no allergies) + member A (veg, peanut). Returns (owner, member_a, code)."""
    owner, _ = make_user(diet="nonveg")
    a, _ = make_user(diet="veg", allergens=["peanut"])
    code = run(owner, group_svc.create_group)["invite_code"]
    run(a, group_svc.join_group, code)
    return owner, a, code


def test_create_group_invite_code(make_user):
    owner, _ = make_user(diet="nonveg")
    run(owner, cart_svc.add_item, "D0002")
    g = run(owner, group_svc.create_group)
    code = g["invite_code"]
    assert len(code) == 8 and set(code) <= set(group_svc.INVITE_ALPHABET)
    assert g["role"] == "owner" and g["status"] == "open" and g["can_checkout"] is True
    assert [m["role"] for m in g["members"]] == ["owner"] and g["members"][0]["is_you"]
    assert [(i["dish_id"], i["quantity"]) for i in g["cart"]["items"]] == [("D0002", 1)]  # the owner's cart
    assert run(owner, group_svc.create_group)["invite_code"] == code  # one open group per owner
    assert cart_of(owner)["group"] == {"invite_code": code, "member_count": 1}
    # Codes are case- and separator-insensitive.
    other, _ = make_user(diet="nonveg")
    assert run(other, group_svc.join_group, f" {code[:4].lower()}-{code[4:]} ")["role"] == "member"


def test_every_members_restrictions_apply_to_owner_adds(group):
    owner, a, code = group
    e = err(owner, cart_svc.add_item, "D0002")  # nonveg: the owner may eat it, member A may not
    assert e.code == "DIET_CONFLICT" and e.details["group_member"] == "group member 1"
    assert "group member 1's diet is veg" in e.message
    e = err(owner, cart_svc.add_item, "D0010")  # peanut
    assert e.code == "ALLERGEN_CONFLICT" and e.details["conflicting_allergens"] == ["peanut"]
    assert lines(owner) == []
    run(owner, cart_svc.add_item, "D0001")
    assert lines(owner) == [("D0001", 1)]


def test_member_adds_are_checked_against_everyone(group, make_user):
    owner, a, code = group
    b, _ = make_user(diet="jain")
    run(b, group_svc.join_group, code)
    # Member B (jain, no allergies) may eat D0010, but member A is allergic to peanut.
    e = err(b, group_svc.add_item, code, "D0010")
    assert e.code == "ALLERGEN_CONFLICT" and e.details["group_member"] == "group member 1"
    # Member A (veg) may eat D0001, but it isn't Jain-friendly for member B.
    e = err(a, group_svc.add_item, code, "D0001")
    assert e.code == "DIET_CONFLICT" and e.details["group_member"] == "group member 2"
    g = run(a, group_svc.add_item, code, "D0005", 2)
    assert g["role"] == "member" and g["can_checkout"] is False
    assert [(i["dish_id"], i["quantity"]) for i in g["cart"]["items"]] == [("D0005", 2)]
    assert lines(owner) == [("D0005", 2)]  # it is the owner's cart
    assert lines(a) == [] and lines(b) == []  # members' own carts are untouched
    run(b, group_svc.update_item, code, "D0005", 3)
    assert lines(owner) == [("D0005", 3)]
    run(a, group_svc.remove_item, code, "D0005")
    assert lines(owner) == []
    assert g["restrictions"] == {"veg_types_allowed": ["veg"], "jain_only": True, "allergens_excluded": ["peanut"]}


def test_join_refused_when_cart_breaks_joiners_restrictions(make_user):
    owner, _ = make_user(diet="nonveg")
    run(owner, cart_svc.add_item, "D0002")
    code = run(owner, group_svc.create_group)["invite_code"]
    version = cart_of(owner)["version"]
    v, _ = make_user(diet="veg")
    e = err(v, group_svc.join_group, code)
    assert e.code == "DIET_CONFLICT" and "You can't join this group order yet" in e.message
    p, _ = make_user(diet="nonveg", allergens=["peanut"])
    run(owner, cart_svc.replace_item, "D0002", "D0010")
    assert err(p, group_svc.join_group, code).code == "ALLERGEN_CONFLICT"
    assert cart_of(owner)["group"]["member_count"] == 1
    assert cart_of(owner)["version"] == version + 1  # only the owner's swap changed it


def test_owner_cap_applies_to_member_adds(group):
    owner, a, code = group
    run(owner, cart_svc.add_item, "D0001", 1, max_total_inr=700)
    e = err(a, group_svc.add_item, code, "D0001", 2)  # 3 × 343 = 1029 > 700
    assert e.code == "BUDGET_EXCEEDED"
    assert lines(owner) == [("D0001", 1)]


def test_only_owner_checks_out_through_normal_checkout(group):
    owner, a, code = group
    run(a, group_svc.add_item, code, "D0001", 2)
    # The member's own checkout sees the member's own (empty) cart, never the group cart.
    assert err(a, checkout.preview_order).code == "CART_EMPTY"
    p = run(owner, checkout.preview_order)
    assert p["total_inr"] == 686
    assert err(a, checkout.place_order, p["confirmation_id"]).code == "CONFIRMATION_INVALID"
    o = run(owner, checkout.place_order, p["confirmation_id"])
    assert o["status"] == "PLACED" and o["total_inr"] == 686
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Order).where(Order.user_id == a)) == 0
        g = s.scalar(select(CartGroup).where(CartGroup.invite_code == code))
        assert g.status == "ordered" and g.order_id == o["order_id"]
    # The group is closed: members see the result (without the owner's order id), the code no longer works.
    seen = run(a, lambda s, u: group_svc.group_view(s, u, group_svc.get_group(s, u, code)))
    assert seen["status"] == "ordered" and seen["cart"] is None
    assert seen["order"]["total_inr"] == 686 and seen["order"]["order_id"] is None
    assert err(a, group_svc.add_item, code, "D0001").code == "NOT_FOUND"
    assert err(a, group_svc.join_group, code).code == "NOT_FOUND"
    assert cart_of(owner)["group"] is None and lines(owner) == []
    # The owner's next cart is a solo cart: their own (nonveg) rules only.
    run(owner, cart_svc.add_item, "D0002")


def test_join_after_preview_invalidates_it(group, make_user):
    owner, a, code = group
    run(owner, cart_svc.add_item, "D0001")
    p = run(owner, checkout.preview_order)
    late, _ = make_user(diet="veg")
    run(late, group_svc.join_group, code)
    assert err(owner, checkout.place_order, p["confirmation_id"]).code == "CART_CHANGED"
    p2 = run(owner, checkout.preview_order)
    run(late, group_svc.leave_group, code)
    assert err(owner, checkout.place_order, p2["confirmation_id"]).code == "CART_CHANGED"


def test_member_profile_change_blocks_checkout(group, make_user):
    owner, a, code = group
    run(owner, cart_svc.add_item, "D0003")  # tree_nut, gluten
    p = run(owner, checkout.preview_order)
    with session_scope() as s:
        user_svc.set_allergens(s, a, ["peanut", "tree_nut"])
    view = cart_of(owner)
    assert view["valid"] is False and view["warnings"][0]["group_member"] == "group member 1"
    e = err(owner, checkout.place_order, p["confirmation_id"])
    assert e.code == "ALLERGEN_CONFLICT"
    assert err(owner, checkout.preview_order).code == "ALLERGEN_CONFLICT"
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Order).where(Order.user_id == owner)) == 0


def test_owner_search_and_menu_use_group_restrictions(group):
    owner, a, code = group
    res = run(owner, search, SearchFilters(limit=20, dishes_per_restaurant=25))
    dishes = [d for r in res["restaurants"] for d in r["dishes"]]
    assert dishes and all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] for d in dishes)
    assert any("Group order" in n for n in res["notes"])
    menu = run(a, group_svc.group_menu, code)
    assert menu["restaurant"] is None and "hasn't picked a restaurant" in menu["message"]
    run(owner, cart_svc.add_item, "D0001")
    menu = run(a, group_svc.group_menu, code)
    ids = {i["dish_id"] for i in menu["items"]}
    assert "D0001" in ids and "D0005" in ids and not ids & {"D0002", "D0010", "D0014", "D0015"}
    # After the member leaves, the owner's own (nonveg) rules apply again.
    run(a, group_svc.leave_group, code)
    res = run(owner, search, SearchFilters(limit=20, dishes_per_restaurant=25))
    assert any(d["veg_type"] == "nonveg" for r in res["restaurants"] for d in r["dishes"])


def test_access_rules(group, make_user):
    owner, a, code = group
    stranger, _ = make_user(diet="nonveg")
    for fn, args in [(group_svc.get_group, ()), (group_svc.group_menu, ()), (group_svc.add_item, ("D0001",)),
                     (group_svc.remove_item, ("D0001",)), (group_svc.leave_group, ()),
                     (group_svc.disband_group, ())]:
        assert err(stranger, fn, code, *args).code == "NOT_FOUND"
    assert err(a, group_svc.disband_group, code).code == "NOT_FOUND"  # members can't disband
    assert err(owner, group_svc.leave_group, code).code == "VALIDATION_ERROR"
    assert err(a, group_svc.join_group, "NOPE2345").code == "NOT_FOUND"
    assert run(a, group_svc.join_group, code)["role"] == "member"  # re-joining is a no-op
    assert run(a, group_svc.my_groups)["groups"][0]["invite_code"] == code
    run(owner, cart_svc.add_item, "D0001")
    out = run(owner, group_svc.disband_group, code)
    assert out["disbanded"] and out["cart"]["group"] is None
    assert lines(owner) == [("D0001", 1)]  # items stay with the owner
    assert run(a, group_svc.my_groups)["groups"] == []
    assert err(a, group_svc.add_item, code, "D0005").code == "NOT_FOUND"


def test_group_full(make_user, monkeypatch):
    monkeypatch.setattr(group_svc, "MAX_MEMBERS", 1)
    owner, _ = make_user(diet="nonveg")
    code = run(owner, group_svc.create_group)["invite_code"]
    run(make_user()[0], group_svc.join_group, code)
    assert err(make_user()[0], group_svc.join_group, code).code == "VALIDATION_ERROR"


def test_rest_flow(client, make_user):
    owner, ot = make_user(diet="nonveg", budget=300)
    a, at = make_user(diet="veg", allergens=["peanut"])
    stranger, st = make_user(diet="veg")
    H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
    r = client.post("/api/groups", headers=H(ot))
    assert r.status_code == 201
    code = r.json()["group"]["invite_code"]
    assert client.post("/api/groups/join", json={"invite_code": code}).status_code == 401
    r = client.post("/api/groups/join", json={"invite_code": code}, headers=H(at))
    assert r.status_code == 200 and r.json()["group"]["role"] == "member"
    r = client.post(f"/api/groups/{code}/items", json={"dish_id": "D0002"}, headers=H(ot))
    assert r.status_code == 409 and r.json()["error_code"] == "DIET_CONFLICT"
    r = client.post("/api/cart/items", json={"dish_id": "D0002"}, headers=H(ot))
    assert r.status_code == 409 and r.json()["error_code"] == "DIET_CONFLICT"
    r = client.post(f"/api/groups/{code}/items", json={"dish_id": "D0005"}, headers=H(at))
    assert r.status_code == 200
    g = r.json()["group"]
    assert g["cart"]["total_inr"] == 286 and "default_budget_inr" not in g["cart"]
    assert all(w["code"] != "EXCEEDS_DEFAULT_BUDGET" for w in g["cart"]["warnings"])
    assert client.get(f"/api/groups/{code}", headers=H(st)).status_code == 404
    assert client.get(f"/api/groups/{code}/menu", headers=H(at)).json()["menu"]["restaurant"]["restaurant_id"] == "R001"
    r = client.post("/api/orders/preview", json={}, headers=H(at))
    assert r.json()["error_code"] == "CART_EMPTY"
    p = client.post("/api/orders/preview", json={}, headers=H(ot)).json()["preview"]
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=H(at))
    assert r.json()["error_code"] == "CONFIRMATION_INVALID"
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=H(ot))
    assert r.status_code == 201 and r.json()["order"]["total_inr"] == 286
    g = client.get(f"/api/groups/{code}", headers=H(at)).json()["group"]
    assert g["status"] == "ordered" and g["order"]["total_inr"] == 286


async def test_mcp_tools_enforce_group_restrictions(live_server):
    owner = eval_token(live_server, diet="nonveg")
    member = eval_token(live_server, diet="veg", allergens=["peanut"])
    H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
    code = httpx.post(f"{live_server}/api/groups", headers=H(owner)).json()["group"]["invite_code"]
    httpx.post(f"{live_server}/api/groups/join", json={"invite_code": code}, headers=H(member)).raise_for_status()
    async with mcp_client(live_server, owner) as c:
        r = await mcp_call(c, "add_to_cart", {"dish_id": "D0002"})
        assert r["is_error"] and r["error_code"] == "DIET_CONFLICT"
        r = await mcp_call(c, "add_to_cart", {"dish_id": "D0010"})
        assert r["is_error"] and r["error_code"] == "ALLERGEN_CONFLICT"
        r = await mcp_call(c, "search_restaurants", {})
        assert r["data"]["restaurants"]
        assert all(d["veg_type"] == "veg" for res in r["data"]["restaurants"] for d in res["dishes"])
        r = await mcp_call(c, "add_to_cart", {"dish_id": "D0001"})
        assert r["ok"] and r["data"]["group"]["member_count"] == 2
