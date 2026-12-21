"""SSE streaming chat (/api/genie/chat/stream): event order, redaction, and the same approval rules as /chat."""

import json

import httpx
import pytest

from app.agent.fake_llm import FakeLLM
from app.agent.loop import Genie
from app.db import session_scope
from app.models import Conversation
from tests.agent.test_genie import ORDER_SCRIPT, orders_of
from tests.conftest import LIVE
from tests.mcp_helpers import eval_token


def parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for block in raw.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        name, data = None, []
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
        events.append((name, json.loads("\n".join(data))))
    return events


def stream(base, token, message, conversation_id=None) -> tuple[httpx.Response, str]:
    with httpx.Client(base_url=base, timeout=60) as c, c.stream(
            "POST", "/api/genie/chat/stream", headers={"Authorization": f"Bearer {token}"},
            json={"message": message, "conversation_id": conversation_id}) as r:
        return r, "".join(r.iter_text())


@pytest.fixture
def scripted(live_server):
    app = LIVE["app"]
    original = app.state.genie_factory
    llm = FakeLLM([])  # one scripted model across requests; tests append steps to llm.steps
    app.state.genie_factory = lambda: Genie(llm, f"{live_server}/mcp")
    yield llm.steps
    app.state.genie_factory = original


def assert_well_ordered(events):
    names = [e for e, _ in events]
    assert names[-1] == "final" and names.count("final") == 1
    first_token = names.index("token") if "token" in names else len(names) - 1
    assert all(n == "token" for n in names[first_token:-1])  # tokens come after every tool event
    tool_events = events[:first_token]
    assert len(tool_events) % 2 == 0
    for i in range(0, len(tool_events), 2):  # MCP calls run one at a time: start then its end
        (s, sd), (e, ed) = tool_events[i], tool_events[i + 1]
        assert (s, e) == ("tool_start", "tool_end")
        assert sd["index"] == ed["index"] == i // 2 and sd["tool"] == ed["tool"] and sd["by"] == ed["by"]
        assert isinstance(ed["ok"], bool) and isinstance(ed["ms"], int) and ed["summary"]
    final = events[-1][1]
    assert "".join(d["text"] for e, d in events if e == "token") == final["text"]
    trace = final["trace"]
    assert [(t["tool"], t["by"], t["ok"]) for t in trace] == [
        (d["tool"], d["by"], d["ok"]) for e, d in tool_events if e == "tool_end"]
    return [d for e, d in tool_events if e == "tool_end"], final


def test_stream_event_order_and_preview(live_server, scripted):
    scripted.extend(ORDER_SCRIPT)
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru")
    r, raw = stream(live_server, token, "something spicy under 300 that arrives in 30 minutes")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ends, final = assert_well_ordered(parse_sse(raw))
    assert [(e["tool"], e["by"]) for e in ends] == [("search_restaurants", "agent"), ("add_to_cart", "agent"),
                                                   ("preview_order", "genie"), ("view_cart", "system")]
    assert ends[0]["summary"].endswith("dishes") and ends[2]["summary"].startswith("preview ₹")
    assert final["ok"] and final["kind"] == "preview" and final["preview"]["preview_id"]
    assert "confirmation_id" not in raw  # the preview's secret never reaches the stream
    assert orders_of(token) == 0


def test_stream_yes_places_with_redacted_confirmation(live_server, scripted):
    scripted.extend(ORDER_SCRIPT)
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru")
    _, raw = stream(live_server, token, "spicy under 300 in 30 min")
    conv_id = parse_sse(raw)[-1][1]["conversation_id"]
    with session_scope() as s:
        secret = s.get(Conversation, conv_id).state["pending"]["confirmation_id"]

    _, raw = stream(live_server, token, "yes", conv_id)
    events = parse_sse(raw)
    ends, final = assert_well_ordered(events)
    assert final["kind"] == "placed" and orders_of(token) == 1
    starts = {d["tool"]: d for e, d in events if e == "tool_start"}
    assert starts["place_order"]["args"]["confirmation_id"] == "…" + secret[-4:]
    assert secret not in raw
    assert [e["tool"] for e in ends] == ["view_cart", "place_order", "view_cart"]
    assert ends[1]["summary"].endswith("PLACED")


def test_stream_conditional_yes_is_not_approval(live_server, scripted):
    scripted.extend(ORDER_SCRIPT)
    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    _, raw = stream(live_server, token, "spicy under 300 in 30 min")
    conv_id = parse_sse(raw)[-1][1]["conversation_id"]
    scripted.append([("ask_user", {"question": "Which item should be two?"})])
    _, raw = stream(live_server, token, "yes but make it two", conv_id)
    _, final = assert_well_ordered(parse_sse(raw))
    assert final["kind"] == "clarify" and orders_of(token) == 0


def test_stream_tool_error_is_reported(live_server, scripted):
    scripted.extend([[("add_to_cart", {"dish_id": "D0010"})],
                     [("final_answer", {"kind": "refuse", "text": "That dish has peanuts."})]])
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru")
    _, raw = stream(live_server, token, "add D0010")
    ends, final = assert_well_ordered(parse_sse(raw))
    assert (ends[0]["tool"], ends[0]["ok"], ends[0]["summary"]) == ("add_to_cart", False, "ALLERGEN_CONFLICT")
    assert final["kind"] == "refuse" and final["text"] == "That dish has peanuts."


def test_stream_errors_before_streaming_are_json(live_server, scripted):
    scripted.append([("final_answer", {"kind": "info", "text": "hi"})])
    a = eval_token(live_server)
    _, raw = stream(live_server, a, "hi")
    conv_id = parse_sse(raw)[-1][1]["conversation_id"]
    r, body = stream(live_server, eval_token(live_server), "yes", conv_id)  # someone else's conversation
    assert r.status_code == 404 and json.loads(body)["error_code"] == "NOT_FOUND"
    assert httpx.post(f"{live_server}/api/genie/chat/stream", json={"message": "hi"}).status_code == 401
    r = httpx.post(f"{live_server}/api/genie/chat/stream", json={"message": ""},
                   headers={"Authorization": f"Bearer {a}"})
    assert r.status_code == 422


def test_stream_internal_failure_ends_with_error_final(live_server):
    app = LIVE["app"]
    original = app.state.genie_factory

    class Broken:
        async def chat(self, *a, **kw):
            raise RuntimeError("boom")

    app.state.genie_factory = Broken
    try:
        token = eval_token(live_server)
        r, raw = stream(live_server, token, "hi")
        events = parse_sse(raw)
        assert r.status_code == 200 and [e for e, _ in events] == ["final"]
        assert events[0][1]["kind"] == "error" and events[0][1]["ok"] is False and "boom" not in raw
    finally:
        app.state.genie_factory = original
