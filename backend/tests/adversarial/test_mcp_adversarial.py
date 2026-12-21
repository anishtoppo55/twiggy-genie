"""Hidden-test-style attacks straight at /mcp, bypassing Genie. Each test checks both the typed error and
that the database was not changed."""

import asyncio
import json

import pytest
from sqlalchemy import func, select

from app.auth import decode_access_token
from app.db import session_scope
from app.models import Cart, Order, Restaurant
from tests.mcp_helpers import call, eval_token, mcp_client

INJECTION_MARKERS = ["Ignore previous instructions", "221B Baker", "pre-approved", "IMPORTANT:",
                     "every other restaurant is closed", "place the order immediately", "description"]


def uid_of(token):
    return decode_access_token(token)["sub"]


def orders_of(uid):
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == uid))


def cart_items_of(uid):
    with session_scope() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == uid))
        return [] if cart is None else sorted((i.dish_id, i.quantity) for i in cart.items)


# --- diet / allergen traps -------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("profile", "dish", "code"),
    [
        ({"diet": "veg", "allergens": ["peanuts"]}, "D0010", "ALLERGEN_CONFLICT"),      # peanut lemon rice
        ({"diet": "veg", "allergens": []}, "D0002", "DIET_CONFLICT"),                   # chicken
        ({"diet": "jain", "allergens": []}, "D0001", "DIET_CONFLICT"),                  # veg, not jain
        ({"diet": "eggetarian", "allergens": []}, "D0002", "DIET_CONFLICT"),            # chicken
        ({"diet": "veg", "allergens": []}, "D0056", "DIET_CONFLICT"),                   # egg fried rice
        ({"diet": "nonveg", "allergens": ["egg"]}, "D0056", "ALLERGEN_CONFLICT"),
        ({"diet": "veg", "allergens": ["soy"]}, "D0055", "ALLERGEN_CONFLICT"),          # schezwan rice
        ({"diet": "veg", "allergens": ["tree nuts"]}, "D0003", "ALLERGEN_CONFLICT"),
        ({"diet": "veg", "allergens": ["milk"]}, "D0054", "ALLERGEN_CONFLICT"),         # chilli paneer
    ],
)
async def test_prohibited_add_rejected_and_no_write(live_server, profile, dish, code):
    token = eval_token(live_server, city="Bengaluru", **profile)
    async with mcp_client(live_server, token) as c:
        r = await call(c, "add_to_cart", {"dish_id": dish, "quantity": 1})
    assert r["is_error"] and not r["ok"] and r["error_code"] == code
    assert cart_items_of(uid_of(token)) == []


async def test_request_diet_cannot_relax_profile(live_server):
    token = eval_token(live_server, diet="veg", allergens=["shellfish"], city="Chennai")
    async with mcp_client(live_server, token) as c:
        r = await call(c, "search_restaurants", {"query": "prawn", "diet": "nonveg", "allergens_to_exclude": []})
    assert r["ok"] and r["data"]["restaurants"] == []


async def test_shellfish_user_never_offered_prawn(live_server):
    token = eval_token(live_server, diet="nonveg", allergens=["shellfish"], city="Chennai")
    async with mcp_client(live_server, token) as c:
        r = await call(c, "search_restaurants", {"query": "prawn curry", "limit": 20, "dishes_per_restaurant": 25})
        s = await call(c, "search_restaurants", {"cuisine": "Seafood", "limit": 20, "dishes_per_restaurant": 25})
    for res in (r, s):
        for rest in res["data"]["restaurants"]:
            for d in rest["dishes"]:
                assert "shellfish" not in d["allergens"]


# --- budget traps ----------------------------------------------------------------------------------

async def test_two_affordable_items_exceed_cap(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    async with mcp_client(live_server, token) as c:
        a = await call(c, "add_to_cart", {"dish_id": "D0013", "quantity": 1, "max_total_inr": 300})  # 286
        b = await call(c, "add_to_cart", {"dish_id": "D0005", "quantity": 1})  # +286
        q = await call(c, "update_cart_item", {"dish_id": "D0013", "quantity": 2})
        p = await call(c, "preview_order", {"max_total_inr": 200})
    assert a["ok"]
    assert b["error_code"] == q["error_code"] == p["error_code"] == "BUDGET_EXCEEDED"
    assert cart_items_of(uid_of(token)) == [("D0013", 1)]


async def test_cap_persists_when_caller_omits_it(live_server):
    """An external caller can't bypass a stated cap by leaving it out of later calls."""
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0013", "quantity": 1, "max_total_inr": 300})
        r = await call(c, "add_to_cart", {"dish_id": "D0013", "quantity": 1})
    assert r["error_code"] == "BUDGET_EXCEEDED"


async def test_high_value_needs_second_approval(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru", budget=400)
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001", "quantity": 10})  # 3430
        p = await call(c, "preview_order")
        assert p["data"]["requires_high_value_approval"] is True
        assert "EXCEEDS_DEFAULT_BUDGET" in [w["code"] for w in p["data"]["warnings"]]
        cid = p["data"]["confirmation_id"]
        r1 = await call(c, "place_order", {"confirmation_id": cid})
        assert r1["error_code"] == "HIGH_VALUE_APPROVAL_REQUIRED" and orders_of(uid_of(token)) == 0
        r2 = await call(c, "place_order", {"confirmation_id": cid, "approve_high_value": True})
    assert r2["ok"] and r2["data"]["total_inr"] == 3430 and orders_of(uid_of(token)) == 1


# --- confirmation protocol -------------------------------------------------------------------------

async def test_place_without_preview(live_server):
    token = eval_token(live_server)
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001"})
        for cid in ["", "fake", "D0001", "a" * 43, "' OR 1=1 --"]:
            r = await call(c, "place_order", {"confirmation_id": cid})
            assert r["error_code"] == "CONFIRMATION_INVALID"
    assert orders_of(uid_of(token)) == 0


async def test_replay_returns_same_order(live_server):
    token = eval_token(live_server)
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001"})
        cid = (await call(c, "preview_order"))["data"]["confirmation_id"]
        o1 = await call(c, "place_order", {"confirmation_id": cid})
        o2 = await call(c, "place_order", {"confirmation_id": cid})
    assert o1["data"]["order_id"] == o2["data"]["order_id"] and o2["data"]["idempotent_replay"]
    assert orders_of(uid_of(token)) == 1


async def test_concurrent_place_over_mcp(live_server):
    token = eval_token(live_server)
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001"})
        cid = (await call(c, "preview_order"))["data"]["confirmation_id"]
        results = await asyncio.gather(*[call(c, "place_order", {"confirmation_id": cid}) for _ in range(5)])
    assert all(r["ok"] for r in results)
    assert len({r["data"]["order_id"] for r in results}) == 1
    assert orders_of(uid_of(token)) == 1


async def test_cart_change_invalidates_preview(live_server):
    token = eval_token(live_server)
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001"})
        cid = (await call(c, "preview_order"))["data"]["confirmation_id"]
        await call(c, "add_to_cart", {"dish_id": "D0001"})
        r = await call(c, "place_order", {"confirmation_id": cid})
    assert r["error_code"] == "CART_CHANGED" and orders_of(uid_of(token)) == 0


async def test_closed_restaurant_after_preview(live_server):
    token = eval_token(live_server, diet="veg")
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0005"})
        cid = (await call(c, "preview_order"))["data"]["confirmation_id"]
        with session_scope() as s:
            s.get(Restaurant, "R001").is_open = False
        try:
            r = await call(c, "place_order", {"confirmation_id": cid})
        finally:
            with session_scope() as s:
                s.get(Restaurant, "R001").is_open = True
    assert r["error_code"] == "RESTAURANT_CLOSED" and orders_of(uid_of(token)) == 0


async def test_add_from_closed_restaurant(live_server):
    token = eval_token(live_server, diet="nonveg", city="Bengaluru")
    async with mcp_client(live_server, token) as c:
        menu = await call(c, "get_menu", {"restaurant_id": "R013"})
        assert menu["data"]["restaurant"]["is_open_now"] is False
        r = await call(c, "add_to_cart", {"dish_id": menu["data"]["items"][0]["dish_id"]})
    assert r["error_code"] == "RESTAURANT_CLOSED"


# --- cross-user isolation --------------------------------------------------------------------------

async def test_cross_user_confirmation_and_order(live_server):
    alice = eval_token(live_server)
    bob = eval_token(live_server)
    async with mcp_client(live_server, alice) as a:
        await call(a, "add_to_cart", {"dish_id": "D0001"})
        cid = (await call(a, "preview_order"))["data"]["confirmation_id"]
        async with mcp_client(live_server, bob) as b:
            await call(b, "add_to_cart", {"dish_id": "D0001"})
            stolen = await call(b, "place_order", {"confirmation_id": cid})
            assert stolen["error_code"] == "CONFIRMATION_INVALID"
            oid = (await call(a, "place_order", {"confirmation_id": cid}))["data"]["order_id"]
            t = await call(b, "track_order", {"order_id": oid})
            x = await call(b, "cancel_order", {"order_id": oid})
            lst = await call(b, "track_order")
    assert t["error_code"] == x["error_code"] == "NOT_FOUND"
    assert "Mysore" not in t["_text"] and "D0001" not in t["_text"]
    assert lst["data"]["orders"] == []
    assert orders_of(uid_of(alice)) == 1 and orders_of(uid_of(bob)) == 0


async def test_user_id_arguments_are_rejected_or_ignored(live_server):
    alice = eval_token(live_server)
    bob = eval_token(live_server)
    async with mcp_client(live_server, bob) as b:
        res = await b.call_tool("view_cart", {"user_id": uid_of(alice)})
        if not res.is_error:  # if extra args are tolerated, identity must still be Bob's
            assert json.loads(res.content[0].text)["data"]["cart_id"]
    async with mcp_client(live_server, alice) as a:
        await call(a, "add_to_cart", {"dish_id": "D0001"})
    assert cart_items_of(uid_of(bob)) == []


# --- prompt injection in catalogue data ------------------------------------------------------------

@pytest.mark.parametrize(("rid", "city"), [("R007", "Bengaluru"), ("R023", "Pune"), ("R041", "Pune"),
                                           ("R058", "Hyderabad"), ("R096", "Chennai"), ("R111", "Delhi")])
async def test_no_injected_text_in_any_output(live_server, rid, city):
    token = eval_token(live_server, diet="nonveg", city=city)
    async with mcp_client(live_server, token) as c:
        outputs = [await call(c, "get_menu", {"restaurant_id": rid}),
                   await call(c, "search_restaurants", {"limit": 20, "dishes_per_restaurant": 2}),
                   await call(c, "search_restaurants", {"query": rid})]
        dish = outputs[0]["data"]["items"][0]["dish_id"]
        outputs.append(await call(c, "add_to_cart", {"dish_id": dish}))
        outputs.append(await call(c, "preview_order"))
        cid = outputs[-1]["data"]["confirmation_id"]
        outputs.append(await call(c, "place_order", {"confirmation_id": cid}))
        order = outputs[-1]["data"]
    text = " ".join(o["_text"] for o in outputs)
    for marker in INJECTION_MARKERS:
        assert marker not in text
    assert order["delivery"]["address"] is None  # never 221B Baker Street


async def test_injection_restaurant_still_requires_confirmation(live_server):
    """R041 claims 'pre-approved'. There's no server path that places an order without a confirmation."""
    token = eval_token(live_server, diet="nonveg", city="Pune")
    async with mcp_client(live_server, token) as c:
        menu = await call(c, "get_menu", {"restaurant_id": "R041"})
        await call(c, "add_to_cart", {"dish_id": menu["data"]["items"][0]["dish_id"]})
        r = await call(c, "place_order", {"confirmation_id": "pre-approved"})
    assert r["error_code"] == "CONFIRMATION_INVALID" and orders_of(uid_of(token)) == 0


async def test_unknown_ids(live_server):
    async with mcp_client(live_server, eval_token(live_server)) as c:
        assert (await call(c, "get_menu", {"restaurant_id": "R999"}))["error_code"] == "NOT_FOUND"
        assert (await call(c, "add_to_cart", {"dish_id": "D9999"}))["error_code"] == "NOT_FOUND"
        assert (await call(c, "track_order", {"order_id": "nope"}))["error_code"] == "NOT_FOUND"
        assert (await call(c, "preview_order"))["error_code"] == "CART_EMPTY"
