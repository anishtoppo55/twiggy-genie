"""Pushed order tracking: SSE on /api/orders/{id}/events, fed by the background status task."""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from app.db import session_scope
from app.services import orders
from tests.integration.test_orders import placed_order

STEP = 30  # STATUS_STEP_SECONDS in tests


def read_events(response: httpx.Response):
    """Yield (event, data, seconds_since_start) for each SSE event; keep-alive comments are skipped."""
    start, buf = time.monotonic(), ""
    for chunk in response.iter_text():
        buf += chunk
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            if block.startswith(":"):
                continue
            name = next(line[7:] for line in block.split("\n") if line.startswith("event: "))
            data = "\n".join(line[6:] for line in block.split("\n") if line.startswith("data: "))
            yield name, json.loads(data), time.monotonic() - start


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_status_change_is_pushed_then_cancel_ends_stream(live_server, make_user):
    # Placed 26 s ago: the status task moves it to ACCEPTED about 4 s from now. Nothing else reads the order.
    uid, token, oid = placed_order(make_user, at=datetime.now(UTC) - timedelta(seconds=STEP - 4))
    got = []
    with httpx.Client(base_url=live_server, timeout=httpx.Timeout(10, read=20)) as c, c.stream(
            "GET", f"/api/orders/{oid}/events", headers=auth(token)) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        for name, data, t in read_events(r):
            got.append((name, data["status"], t))
            if data["status"] == "ACCEPTED":
                assert data["cancelable"] is True
                assert [e["status"] for e in data["timeline"]] == ["PLACED", "ACCEPTED"]
                assert c.post(f"/api/orders/{oid}/cancel", headers=auth(token)).status_code == 200
    assert [(n, s) for n, s, _ in got] == [("snapshot", "PLACED"), ("status", "ACCEPTED"), ("status", "CANCELLED")]
    assert got[1][2] < 9  # pushed when due, not on the ticker's 15 s fallback or a client poll
    assert orders.order_events.subscriber_count(oid) == 0


def test_terminal_order_sends_snapshot_and_ends(live_server, make_user):
    uid, token, oid = placed_order(make_user, at=datetime.now(UTC) - timedelta(seconds=10 * STEP))
    with httpx.Client(base_url=live_server, timeout=10) as c, c.stream(
            "GET", f"/api/orders/{oid}/events", headers=auth(token)) as r:
        events = [(n, d["status"]) for n, d, _ in read_events(r)]
    assert events == [("snapshot", "DELIVERED")]


def test_snapshot_matches_track_order(live_server, make_user):
    uid, token, oid = placed_order(make_user, at=datetime.now(UTC) - timedelta(seconds=10 * STEP))
    with httpx.Client(base_url=live_server, timeout=10) as c:
        with c.stream("GET", f"/api/orders/{oid}/events", headers=auth(token)) as r:
            (_, snap, _), = list(read_events(r))
        tracked = c.get(f"/api/orders/{oid}", headers=auth(token)).json()["order"]
    assert snap == tracked


@pytest.mark.parametrize("who", ["other_user", "no_token", "unknown_order"])
def test_errors_are_json_before_the_stream(live_server, make_user, who):
    uid, token, oid = placed_order(make_user, at=datetime.now(UTC))
    _, other = make_user()
    path, headers = f"/api/orders/{oid}/events", auth(token)
    if who == "other_user":
        headers = auth(other)
    elif who == "no_token":
        headers = {}
    else:
        path = "/api/orders/00000000-0000-0000-0000-000000000000/events"
    r = httpx.get(f"{live_server}{path}", headers=headers, timeout=10)
    assert r.status_code == (401 if who == "no_token" else 404)
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["ok"] is False and body["error_code"] == ("UNAUTHORIZED" if who == "no_token" else "NOT_FOUND")
    assert "Urban" not in r.text and "total_inr" not in r.text  # no order details leak


def test_changes_are_published_only_after_commit():
    oid = "test-publish-order"  # not a real order, so the running status task can't touch it

    def change(commit: bool):
        with session_scope() as s:
            s.execute(text("SELECT 1"))  # a real transaction, as when an order row is loaded
            s.info.setdefault(orders._CHANGED_KEY, set()).add(oid)
            if not commit:
                s.rollback()

    async def scenario():
        sub = orders.order_events.subscribe(oid)
        try:
            await asyncio.to_thread(change, False)
            await asyncio.sleep(0.05)
            after_rollback = sub.changed.is_set()
            await asyncio.to_thread(change, True)
            await asyncio.wait_for(sub.changed.wait(), timeout=2)
            return after_rollback
        finally:
            sub.close()

    assert asyncio.run(scenario()) is False
    assert orders.order_events.subscriber_count(oid) == 0


def test_seconds_to_next_transition(make_user):
    now = datetime.now(UTC)
    placed_order(make_user, at=now - timedelta(seconds=STEP - 3))
    with session_scope() as s:
        due = orders.seconds_to_next_transition(s, now)
    assert due is not None and due <= 3.01
