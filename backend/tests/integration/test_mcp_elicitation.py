"""Task 22: the second high-value approval as MCP elicitation (InputRequiredResult) for clients that support it."""

import pytest
from mcp import types
from sqlalchemy import func, select

from app.auth import decode_access_token
from app.db import session_scope
from app.models import Order
from tests.mcp_helpers import call, eval_token, mcp_client


def orders_of(token):
    uid = decode_access_token(token)["sub"]
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == uid))


def answering(action, approve=None):
    asked = []

    async def cb(context, params):
        asked.append(params)
        content = None if approve is None else {"approve": approve}
        return types.ElicitResult(action=action, content=content)
    return cb, asked


async def preview(c, dish="D0001", qty=10):
    await call(c, "add_to_cart", {"dish_id": dish, "quantity": qty})
    p = await call(c, "preview_order")
    return p["data"]


async def test_accepting_the_form_places_the_order(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering("accept", True)
    async with mcp_client(live_server, token, elicitation_callback=cb) as c:
        p = await preview(c)  # 10 x 343 = 3430
        assert p["requires_high_value_approval"] is True
        r = await call(c, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert r["ok"] and r["data"]["total_inr"] == 3430 and orders_of(token) == 1
    assert len(asked) == 1 and asked[0].mode == "form" and "3430" in asked[0].message
    assert asked[0].requested_schema["properties"]["approve"]["type"] == "boolean"


@pytest.mark.parametrize(("action", "approve"), [("decline", None), ("cancel", None), ("accept", False)])
async def test_not_approving_places_nothing(live_server, action, approve):
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering(action, approve)
    async with mcp_client(live_server, token, elicitation_callback=cb) as c:
        p = await preview(c)
        r = await call(c, "place_order", {"confirmation_id": p["confirmation_id"]})
        assert r["error_code"] == "HIGH_VALUE_APPROVAL_REQUIRED" and r["is_error"]
        assert len(asked) == 1 and orders_of(token) == 0
        # the flag contract still works afterwards with the same confirmation
        r2 = await call(c, "place_order", {"confirmation_id": p["confirmation_id"], "approve_high_value": True})
    assert r2["ok"] and orders_of(token) == 1 and len(asked) == 1


async def test_flag_skips_the_form(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering("decline")
    async with mcp_client(live_server, token, elicitation_callback=cb) as c:
        p = await preview(c)
        r = await call(c, "place_order", {"confirmation_id": p["confirmation_id"], "approve_high_value": True})
    assert r["ok"] and asked == [] and orders_of(token) == 1


async def test_low_value_order_is_not_elicited(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering("decline")
    async with mcp_client(live_server, token, elicitation_callback=cb) as c:
        p = await preview(c, qty=1)
        assert p["requires_high_value_approval"] is False
        r = await call(c, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert r["ok"] and asked == [] and orders_of(token) == 1


async def test_form_does_not_bypass_other_checks(live_server):
    """An approved form still goes through the full server-side check (here: a bad confirmation)."""
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering("accept", True)
    async with mcp_client(live_server, token, elicitation_callback=cb) as c:
        await preview(c)
        r = await call(c, "place_order", {"confirmation_id": "not-a-real-confirmation"})
    assert r["error_code"] == "CONFIRMATION_INVALID" and asked == [] and orders_of(token) == 0


async def test_legacy_protocol_client_keeps_flag_contract(live_server):
    """A handshake-era client (no InputRequiredResult support) gets the plain typed error, even with a callback."""
    token = eval_token(live_server, diet="veg", city="Bengaluru")
    cb, asked = answering("accept", True)
    async with mcp_client(live_server, token, elicitation_callback=cb, mode="legacy") as c:
        p = await preview(c)
        r = await call(c, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert r["error_code"] == "HIGH_VALUE_APPROVAL_REQUIRED" and asked == [] and orders_of(token) == 0
