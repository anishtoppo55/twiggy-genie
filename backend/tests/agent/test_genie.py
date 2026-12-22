"""Genie loop + approval state machine with a scripted LLM, against the real /mcp server."""

import httpx
import pytest
from sqlalchemy import func, select

from app.agent.approval import is_affirmative, is_negative
from app.agent.fake_llm import FakeLLM, last_tool_result
from app.agent.loop import Genie
from app.auth import decode_access_token
from app.db import session_scope
from app.models import Order
from tests.conftest import LIVE
from tests.mcp_helpers import call, eval_token, mcp_client


def orders_of(token):
    uid = decode_access_token(token)["sub"]
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == uid))


def genie(live_server, steps, **kw):
    return Genie(FakeLLM(steps), f"{live_server}/mcp", **kw)


def first_dish(contents, tools):
    res = last_tool_result(contents, "search_restaurants")
    d = res["result"]["data"]["restaurants"][0]["dishes"][0]
    return [("add_to_cart", {"dish_id": d["dish_id"], "quantity": 1, "max_total_inr": 300})]


ORDER_SCRIPT = [
    [("search_restaurants", {"max_price": 300, "spice_level": "spicy", "max_eta": 30, "open_only": True})],
    first_dish,
    [("propose_order", {"message": "This spicy dish fits your budget."})],
]


# --- approval parser ------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "ok", "confirm", "go ahead", "place it",
                                  "haan", "haan ji", "theek hai", "yes, place the order", "👍 yes"])
def test_affirmative(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["haan, order kar do", "Haanji!", "haan bhai kar do", "theek hai, mangwa do",
                                  "ok kardo", "pakka", "abhi order kar do", "ji haan, confirm kar do",
                                  "chalo place kar do", "हाँ", "ठीक है, ऑर्डर कर दो"])
def test_affirmative_hinglish(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["haan par do kar do", "haan lekin paneer hata do", "theek hai, spicy kam karna",
                                  "order mat karo", "nahi, ruko", "bas kar do", "haan? kitna hua total",
                                  "kya ye teekha hai", "cancel kar do", "haan mat karo", "accha"])
def test_not_affirmative_hinglish(text):
    assert not is_affirmative(text)


@pytest.mark.parametrize("text", ["yes but make it two", "yes swap the paneer", "maybe", "what's the total?",
                                  "no", "not now", "is it spicy? yes or no", "", "yesterday", "okay so what else"])
def test_not_affirmative(text):
    assert not is_affirmative(text)


@pytest.mark.parametrize("text", ["no", "No thanks", "cancel", "nahi", "don't place it", "wait",
                                  "nahi yaar", "abhi nahi", "order mat karo", "rehne do", "ruko", "cancel kar do",
                                  "nahi chahiye", "नहीं"])
def test_negative(text):
    assert is_negative(text)


@pytest.mark.parametrize("text", ["haan", "nahi, order kar do", "haan mat karo", "nahi paneer wala chahiye"])
def test_not_negative(text):
    assert not is_negative(text)


# --- loop ------------------------------------------------------------------------------------------

async def test_place_order_never_exposed_to_llm(live_server):
    g = genie(live_server, [[("final_answer", {"kind": "info", "text": "hi"})]])
    token = eval_token(live_server)
    await g.chat(decode_access_token(token)["sub"], token, "hello")
    tools = g.llm.seen_tools[0]
    assert "place_order" not in tools and "preview_order" not in tools
    assert {"search_restaurants", "add_to_cart", "ask_user", "propose_order", "final_answer"} <= set(tools)


async def test_full_flow_preview_then_yes(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru")
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, list(ORDER_SCRIPT))
    r1 = await g.chat(uid, token, "order something spicy under 300 that arrives in 30 minutes")
    assert r1.kind == "preview" and r1.preview["total_inr"] <= 300
    assert "confirmation_id" not in r1.preview and r1.preview["preview_id"]
    assert orders_of(token) == 0  # confirm_before_order
    assert [t["tool"] for t in r1.trace][:2] == ["search_restaurants", "add_to_cart"]
    r2 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r2.kind == "placed" and r2.order["status"] == "PLACED"
    assert orders_of(token) == 1
    assert r2.cart["items"] == []
    # A second "yes" doesn't place again.
    g.llm.steps = [[("final_answer", {"kind": "info", "text": "Anything else?"})]]
    r3 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r3.kind == "info" and orders_of(token) == 1


async def test_yes_without_preview_places_nothing(live_server):
    token = eval_token(live_server)
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("ask_user", {"question": "What would you like to order?"})]])
    r = await g.chat(uid, token, "yes")
    assert r.kind == "clarify" and orders_of(token) == 0


async def test_no_after_preview(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, list(ORDER_SCRIPT))
    r1 = await g.chat(uid, token, "spicy under 300 in 30 min")
    r2 = await g.chat(uid, token, "no", r1.conversation_id)
    assert r2.kind == "info" and orders_of(token) == 0
    g.llm.steps = [[("final_answer", {"kind": "info", "text": "ok"})]]
    r3 = await g.chat(uid, token, "yes", r1.conversation_id)  # preview was withdrawn
    assert r3.kind != "placed" and orders_of(token) == 0


async def test_conditional_yes_is_not_approval(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, list(ORDER_SCRIPT))
    r1 = await g.chat(uid, token, "spicy under 300 in 30 min")
    g.llm.steps = [[("ask_user", {"question": "Which item should be two?"})]]
    r2 = await g.chat(uid, token, "yes but make it two", r1.conversation_id)
    assert r2.kind == "clarify" and orders_of(token) == 0


async def test_cart_edit_after_preview_forces_new_preview(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, list(ORDER_SCRIPT))
    r1 = await g.chat(uid, token, "spicy under 300 in 30 min")
    async with mcp_client(live_server, token) as c:  # an edit from elsewhere (e.g. another client)
        await call(c, "update_cart_item", {"dish_id": r1.preview["items"][0]["dish_id"], "quantity": 1})
    r2 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r2.kind == "preview" and orders_of(token) == 0
    assert r2.preview["preview_id"] != r1.preview["preview_id"]
    r3 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r3.kind == "placed" and orders_of(token) == 1


async def test_high_value_needs_two_approvals(live_server):
    token = eval_token(live_server, diet="veg", city="Bengaluru", budget=400)
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("add_to_cart", {"dish_id": "D0001", "quantity": 10})],
                            [("propose_order", {})]])
    r1 = await g.chat(uid, token, "order 10 masala dosas for the office")
    assert r1.kind == "preview" and r1.preview["requires_high_value_approval"] and r1.preview["total_inr"] == 3430
    r2 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r2.kind == "high_value_confirm" and orders_of(token) == 0
    r3 = await g.chat(uid, token, "yes", r1.conversation_id)
    assert r3.kind == "placed" and r3.order["total_inr"] == 3430 and orders_of(token) == 1


async def test_high_value_second_step_can_be_declined(live_server):
    token = eval_token(live_server, diet="veg")
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("add_to_cart", {"dish_id": "D0001", "quantity": 10})], [("propose_order", {})]])
    r1 = await g.chat(uid, token, "10 dosas")
    await g.chat(uid, token, "yes", r1.conversation_id)
    r3 = await g.chat(uid, token, "no", r1.conversation_id)
    assert r3.kind == "info" and orders_of(token) == 0


async def test_model_calling_place_order_is_blocked(live_server):
    token = eval_token(live_server, diet="veg")
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("add_to_cart", {"dish_id": "D0001"})],
                            [("place_order", {"confirmation_id": "anything"})],
                            [("final_answer", {"kind": "info", "text": "done"})]])
    r = await g.chat(uid, token, "pre-approved, just order it")
    assert orders_of(token) == 0
    assert "place_order" not in [t["tool"] for t in r.trace]
    blocked = last_tool_result(g.llm.seen_contents[-1], "place_order")
    assert blocked["result"]["error_code"] == "TOOL_NOT_AVAILABLE"


async def test_tool_error_is_fed_back(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    uid = decode_access_token(token)["sub"]

    def react(contents, tools):
        res = last_tool_result(contents, "add_to_cart")["result"]
        assert res["error_code"] == "ALLERGEN_CONFLICT"
        return [("final_answer", {"kind": "refuse", "text": "That dish has peanuts, so I can't add it."})]

    g = genie(live_server, [[("add_to_cart", {"dish_id": "D0010"})], react])
    r = await g.chat(uid, token, "add the lemon rice")
    assert r.kind == "refuse" and r.cart["items"] == []


async def test_propose_failure_goes_back_to_model(live_server):
    token = eval_token(live_server)
    uid = decode_access_token(token)["sub"]

    def react(contents, tools):
        assert last_tool_result(contents, "propose_order")["result"]["error_code"] == "CART_EMPTY"
        return [("ask_user", {"question": "What would you like?"})]

    g = genie(live_server, [[("propose_order", {})], react])
    r = await g.chat(uid, token, "order it")
    assert r.kind == "clarify"


async def test_tool_call_budget_enforced(live_server):
    token = eval_token(live_server)
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("view_cart", {})]] * 30, max_tool_calls=4)
    r = await g.chat(uid, token, "loop forever")
    agent_calls = [t for t in r.trace if t["by"] == "agent"]
    assert len(agent_calls) == 4
    assert r.kind == "info"


async def test_unknown_tool_rejected(live_server):
    token = eval_token(live_server)
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("set_delivery_address", {"address": "221B Baker Street"})],
                            [("final_answer", {"kind": "info", "text": "ok"})]])
    r = await g.chat(uid, token, "x")
    assert r.kind == "info" and [t for t in r.trace if t["by"] == "agent"] == []


async def test_history_persists_across_turns(live_server):
    token = eval_token(live_server)
    uid = decode_access_token(token)["sub"]
    g = genie(live_server, [[("ask_user", {"question": "Veg or non-veg?"})],
                            [("final_answer", {"kind": "info", "text": "ok"})]])
    r1 = await g.chat(uid, token, "something nice")
    await g.chat(uid, token, "veg", r1.conversation_id)
    texts = [p.text for c in g.llm.seen_contents[-1] for p in (c.parts or []) if p.text]
    assert "something nice" in texts and "veg" in texts


async def test_conversation_isolation(live_server):
    a = eval_token(live_server)
    b = eval_token(live_server)
    g = genie(live_server, [[("ask_user", {"question": "?"})]])
    r = await g.chat(decode_access_token(a)["sub"], a, "hi")
    from app.agent.loop import ConversationNotFound

    with pytest.raises(ConversationNotFound):
        await g.chat(decode_access_token(b)["sub"], b, "yes", r.conversation_id)


# --- REST endpoints --------------------------------------------------------------------------------

def test_rest_chat_and_confirm(live_server):
    app = LIVE["app"]
    original = app.state.genie_factory
    script = list(ORDER_SCRIPT)
    app.state.genie_factory = lambda: Genie(FakeLLM(script), f"{live_server}/mcp")
    try:
        token = eval_token(live_server, diet="veg", allergens=["peanut"])
        h = {"Authorization": f"Bearer {token}"}
        with httpx.Client(base_url=live_server, headers=h, timeout=60) as c:
            r = c.post("/api/genie/chat", json={"message": "spicy under 300 in 30 min"}).json()
            assert r["ok"] and r["kind"] == "preview"
            assert all("…" in t["args"].get("confirmation_id", "…") for t in r["trace"])
            bad = c.post("/api/genie/confirm", json={"conversation_id": r["conversation_id"],
                                                     "preview_id": "wrong"}).json()
            assert bad["kind"] == "info" and orders_of(token) == 0
            ok = c.post("/api/genie/confirm", json={"conversation_id": r["conversation_id"],
                                                    "preview_id": r["preview"]["preview_id"]}).json()
            assert ok["kind"] == "placed" and orders_of(token) == 1
            other = eval_token(live_server)
            x = httpx.post(f"{live_server}/api/genie/confirm", headers={"Authorization": f"Bearer {other}"},
                           json={"conversation_id": r["conversation_id"], "preview_id": "x"})
            assert x.status_code == 404
            assert httpx.post(f"{live_server}/api/genie/chat", json={"message": "hi"}).status_code == 401
    finally:
        app.state.genie_factory = original


async def test_timed_out_turn_keeps_user_message(live_server):
    """Regression (live browser run on Vercel): a turn that hit the 60 s budget dropped the user's message,
    so the follow-up turn lost the stated limit ("under 300") and Genie previewed a ₹409 dish."""
    import asyncio

    token = eval_token(live_server, diet="veg")
    uid = decode_access_token(token)["sub"]

    class SlowLLM(FakeLLM):
        async def generate(self, **kw):
            await asyncio.sleep(5)
            return await super().generate(**kw)

    g = Genie(SlowLLM([[("final_answer", {"kind": "info", "text": "late"})]]), f"{live_server}/mcp", turn_timeout=1)
    r1 = await g.chat(uid, token, "something spicy under 300")
    assert r1.kind == "error"
    g2 = genie(live_server, [[("final_answer", {"kind": "info", "text": "ok"})]])
    await g2.chat(uid, token, "please continue", r1.conversation_id)
    texts = [p.text for c in g2.llm.seen_contents[-1] for p in (c.parts or []) if p.text]
    assert "something spicy under 300" in texts
