"""End-to-end smoke test of a running Twiggy deployment over MCP Streamable HTTP.

    backend/.venv/bin/python scripts/smoke_remote.py --base-url https://<name>.duckdns.org

Gets a fresh evaluator token, then runs: list tools -> search -> add -> preview -> place -> replay -> track
-> cancel, plus a few must-fail checks. Exits non-zero on any failure.
"""

import argparse
import asyncio
import json
import sys
import time

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REQUIRED = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
            "track_order", "cancel_order"}


async def run(base: str) -> int:
    failures = 0

    def check(label: str, cond: bool, detail: str = "") -> None:
        nonlocal failures
        print(f"  [{'PASS' if cond else 'FAIL'}] {label}{(' - ' + detail) if detail else ''}")
        failures += 0 if cond else 1

    t0 = time.perf_counter()
    r = httpx.post(f"{base}/api/eval/token", json={"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru",
                                                    "budget": 500}, timeout=30)
    check("POST /api/eval/token", r.status_code == 200 and list(r.json()) == ["token"], f"HTTP {r.status_code}")
    token = r.json()["token"]
    r = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                   headers={"Accept": "application/json, text/event-stream"}, timeout=30)
    check("/mcp without token is 401", r.status_code == 401, f"HTTP {r.status_code}")

    async def call(c, tool, args=None):
        res = await c.call_tool(tool, args or {})
        body = res.structured_content or json.loads(res.content[0].text)
        return body

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                  timeout=httpx2.Timeout(30.0, read=120.0)) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
            print(f"  connected: protocol {c.protocol_version}")
            names = {t.name for t in (await c.list_tools()).tools}
            check("all 8 required tools listed", REQUIRED <= names, ", ".join(sorted(names)))

            s = await call(c, "search_restaurants", {"max_price": 300, "spice_level": "spicy", "max_eta": 30,
                                                     "open_only": True})
            rests = (s.get("data") or {}).get("restaurants") or []
            check("search_restaurants (spicy, <=300, <=30 min)", s["ok"] and bool(rests), f"{len(rests)} restaurants")
            if not rests:
                return failures + 1
            dish = rests[0]["dishes"][0]
            print(f"    picked {dish['dish_id']} {dish['name']} Rs{dish['price_inr']} ETA {dish['eta_minutes']}m "
                  f"from {rests[0]['name']}")
            check("no peanut in results", all("peanut" not in d["allergens"] for r_ in rests for d in r_["dishes"]))

            m = await call(c, "get_menu", {"restaurant_id": "R001"})
            check("get_menu R001", m["ok"] and "D0010" not in {i["dish_id"] for i in m["data"]["items"]},
                  "peanut dish D0010 hidden")
            bad = await call(c, "add_to_cart", {"dish_id": "D0010"})
            check("add peanut dish rejected", bad.get("error_code") == "ALLERGEN_CONFLICT", bad.get("error_code"))

            a = await call(c, "add_to_cart", {"dish_id": dish["dish_id"], "quantity": 1, "max_total_inr": 300})
            check("add_to_cart", a["ok"], f"total Rs{a['data']['total_inr']}" if a["ok"] else a.get("error_code"))
            check("view_cart", (await call(c, "view_cart"))["ok"])

            fake = await call(c, "place_order", {"confirmation_id": "made-up"})
            check("place_order with fake ID rejected", fake.get("error_code") == "CONFIRMATION_INVALID")

            p = await call(c, "preview_order")
            check("preview_order", p["ok"], f"total Rs{p['data']['total_inr']}, ETA {p['data']['eta_minutes']}m"
                  if p["ok"] else p.get("error_code"))
            cid = p["data"]["confirmation_id"]
            o = await call(c, "place_order", {"confirmation_id": cid})
            check("place_order", o["ok"] and o["data"]["status"] == "PLACED")
            oid = o["data"]["order_id"]
            rep = await call(c, "place_order", {"confirmation_id": cid})
            check("replay returns same order", rep["ok"] and rep["data"]["order_id"] == oid
                  and rep["data"]["idempotent_replay"])
            t = await call(c, "track_order", {"order_id": oid})
            check("track_order", t["ok"], t["data"]["status"] if t["ok"] else "")
            x = await call(c, "cancel_order", {"order_id": oid})
            check("cancel_order", x["ok"] and x["data"]["status"] == "CANCELLED")

    print(f"done in {time.perf_counter() - t0:.1f}s, {failures} failure(s)")
    return failures


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    return 1 if asyncio.run(run(args.base_url.rstrip("/"))) else 0


if __name__ == "__main__":
    sys.exit(main())
