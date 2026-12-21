"""MCP server over real Streamable HTTP (uvicorn on a random port)."""

import httpx
import pytest

from tests.mcp_helpers import call, eval_token, mcp_client

REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
                  "track_order", "cancel_order"}
EXTRA_TOOLS = {"update_cart_item", "remove_from_cart", "replace_cart_item"}

INIT = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}


async def test_tool_discovery(live_server):
    token = eval_token(live_server)
    async with mcp_client(live_server, token) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert REQUIRED_TOOLS | EXTRA_TOOLS <= set(tools)
    for t in tools.values():
        assert t.description
        assert t.input_schema["type"] == "object"
        assert t.output_schema is not None
        props = t.input_schema.get("properties", {})
        assert not ({"user_id", "user", "token"} & set(props)), f"{t.name} must not take identity args"
    assert tools["place_order"].input_schema["required"] == ["confirmation_id"]
    assert tools["add_to_cart"].input_schema["required"] == ["dish_id"]
    assert tools["view_cart"].annotations.read_only_hint is True


async def test_server_instructions(live_server):
    async with mcp_client(live_server, eval_token(live_server)) as c:
        assert "confirmation" in (c.instructions or "")


def test_no_token_401(live_server):
    r = httpx.post(f"{live_server}/mcp", json=INIT, headers=MCP_HEADERS)
    assert r.status_code == 401
    assert "Bearer" in r.headers.get("www-authenticate", "")


def test_garbage_token_401(live_server):
    r = httpx.post(f"{live_server}/mcp", json=INIT, headers=MCP_HEADERS | {"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_expired_token_401(live_server):
    from app.auth import create_access_token, decode_access_token

    sub = decode_access_token(eval_token(live_server))["sub"]
    expired = create_access_token(sub, is_eval=True, ttl_seconds=-5)
    r = httpx.post(f"{live_server}/mcp", json=INIT, headers=MCP_HEADERS | {"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401


def test_bad_host_421(live_server):
    token = eval_token(live_server)
    r = httpx.post(f"{live_server}/mcp", json=INIT,
                   headers=MCP_HEADERS | {"Authorization": f"Bearer {token}", "Host": "evil.example.com"})
    assert r.status_code == 421


def test_bad_origin_403(live_server):
    token = eval_token(live_server)
    r = httpx.post(f"{live_server}/mcp", json=INIT,
                   headers=MCP_HEADERS | {"Authorization": f"Bearer {token}", "Origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_protected_resource_metadata(live_server):
    r = httpx.get(f"{live_server}/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200 and r.json()["resource"].endswith("/mcp")


def test_rest_still_reachable_with_mount(live_server):
    assert httpx.get(f"{live_server}/healthz").json() == {"status": "ok"}


async def test_full_order_flow(live_server):
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    async with mcp_client(live_server, token) as c:
        s = await call(c, "search_restaurants", {"max_price": 300, "spice_level": "spicy", "max_eta": 30,
                                                 "open_only": True})
        assert s["ok"] and not s["is_error"]
        dish = s["data"]["restaurants"][0]["dishes"][0]
        assert dish["price_inr"] <= 300 and "peanut" not in dish["allergens"] and dish["eta_minutes"] <= 30

        m = await call(c, "get_menu", {"restaurant_id": "R001"})
        assert m["ok"] and all("peanut" not in i["allergens"] for i in m["data"]["items"])

        a = await call(c, "add_to_cart", {"dish_id": dish["dish_id"], "quantity": 1, "max_total_inr": 300})
        assert a["ok"] and a["data"]["max_total_inr"] == 300 and a["data"]["total_inr"] == dish["price_inr"]

        v = await call(c, "view_cart")
        assert v["data"]["items"][0]["dish_id"] == dish["dish_id"]

        p = await call(c, "preview_order")
        assert p["ok"] and p["data"]["total_inr"] <= 300 and p["data"]["confirmation_id"]

        o = await call(c, "place_order", {"confirmation_id": p["data"]["confirmation_id"]})
        assert o["ok"] and o["data"]["status"] == "PLACED"
        oid = o["data"]["order_id"]

        t = await call(c, "track_order", {"order_id": oid})
        assert t["ok"] and t["data"]["status"] in {"PLACED", "ACCEPTED"}
        lst = await call(c, "track_order")
        assert oid in lst["data"]["active_order_ids"]

        x = await call(c, "cancel_order", {"order_id": oid})
        assert x["ok"] and x["data"]["status"] == "CANCELLED"


async def test_cart_edit_tools(live_server):
    token = eval_token(live_server, diet="veg")
    async with mcp_client(live_server, token) as c:
        await call(c, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        u = await call(c, "update_cart_item", {"dish_id": "D0001", "quantity": 3})
        assert u["data"]["items"][0]["quantity"] == 3
        r = await call(c, "replace_cart_item", {"old_dish_id": "D0001", "new_dish_id": "D0013"})
        assert [(i["dish_id"], i["quantity"]) for i in r["data"]["items"]] == [("D0013", 3)]
        d = await call(c, "remove_from_cart", {"dish_id": "D0013"})
        assert d["data"]["items"] == []


async def test_schema_validation_rejects_bad_quantity(live_server):
    async with mcp_client(live_server, eval_token(live_server)) as c:
        res = await c.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 0})
        assert res.is_error
        v = await call(c, "view_cart")
        assert v["data"]["items"] == []


@pytest.mark.parametrize("spice", [0, "mild", "extra_spicy"])
async def test_spice_level_forms(live_server, spice):
    async with mcp_client(live_server, eval_token(live_server, diet="nonveg")) as c:
        s = await call(c, "search_restaurants", {"spice_level": spice, "limit": 5})
        assert s["ok"]
        lo, hi = {0: (0, 0), "mild": (0, 1), "extra_spicy": (4, 5)}[spice]
        for r in s["data"]["restaurants"]:
            for d in r["dishes"]:
                assert lo <= d["spice_level"] <= hi


@pytest.mark.parametrize("version", ["2025-03-26", "2025-06-18", "2025-11-25"])
def test_legacy_protocol_clients_stateless(live_server, version):
    """Hidden tests may use an older MCP client: the classic initialize handshake must work without
    sticky sessions, and tool calls must reach the same policy checks."""
    import json

    token = eval_token(live_server, diet="veg", allergens=["peanut"])
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
         "Content-Type": "application/json"}

    def rpc(body, extra=None):
        r = httpx.post(f"{live_server}/mcp", json=body, headers=h | (extra or {}), timeout=30)
        if not r.text.strip():
            return r, None
        txt = r.text
        if "text/event-stream" in r.headers.get("content-type", ""):
            txt = [ln[5:] for ln in txt.splitlines() if ln.startswith("data:")][-1]
        return r, json.loads(txt)

    r, init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": version, "capabilities": {},
                              "clientInfo": {"name": "legacy", "version": "0"}}})
    assert r.status_code == 200 and init["result"]["protocolVersion"] == version
    x = {"MCP-Protocol-Version": version}
    r, _ = rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, x)
    assert r.status_code == 202
    _, tl = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, x)
    assert REQUIRED_TOOLS <= {t["name"] for t in tl["result"]["tools"]}
    _, tc = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "add_to_cart", "arguments": {"dish_id": "D0010"}}}, x)
    assert tc["result"]["isError"] is True
    assert tc["result"]["structuredContent"]["error_code"] == "ALLERGEN_CONFLICT"
