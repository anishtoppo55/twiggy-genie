"""Genie's MCP client: the agent reaches commerce only through the same /mcp tools external clients use."""

import json
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


# Streaming hook: on_event(event_name, payload). Payloads are already redacted.
EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


def redact_args(args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    if "confirmation_id" in out:
        out["confirmation_id"] = "…" + str(out["confirmation_id"])[-4:]
    return out


def summarize(body: dict[str, Any]) -> str:
    """One-line, secret-free description of a tool result for the live trace."""
    if not body.get("ok"):
        return str(body.get("error_code") or "error")
    d = body.get("data")
    if not isinstance(d, dict):
        return "ok"
    if "restaurants" in d:
        rs = d["restaurants"] or []
        return f"{len(rs)} restaurants, {sum(len(r.get('dishes') or []) for r in rs)} dishes"
    if "requires_high_value_approval" in d:
        return f"preview ₹{d.get('total_inr')}, ETA {d.get('eta_minutes')} min"
    if "order_id" in d and "status" in d:
        return f"order {str(d['order_id'])[:8]} {d['status']}"
    if "orders" in d:
        return f"{len(d['orders'] or [])} orders"
    if "items" in d and "total_inr" in d:
        return f"cart: {sum(i.get('quantity', 0) for i in d['items'] or [])} items, ₹{d['total_inr']}"
    if "dishes" in d:
        return f"{len(d['dishes'] or [])} dishes"
    return "ok"


class MCPSession:
    def __init__(self, client: Client):
        self._client = client
        self.calls: list[dict[str, Any]] = []
        self._tools = None
        self.on_event: EventSink | None = None

    async def list_tools(self):
        if self._tools is None:
            self._tools = (await self._client.list_tools()).tools
        return self._tools

    async def call(self, tool: str, args: dict[str, Any], by: str = "agent") -> dict[str, Any]:
        index = len(self.calls)
        if self.on_event:
            await self.on_event("tool_start", {"index": index, "tool": tool, "args": redact_args(args), "by": by})
        t0 = time.perf_counter()
        try:
            res = await self._client.call_tool(tool, args)
            body = res.structured_content
            if body is None:
                text = "".join(getattr(c, "text", "") for c in res.content)
                try:
                    body = json.loads(text)
                except ValueError:
                    body = {"ok": not res.is_error, "error_code": "TOOL_ERROR" if res.is_error else None,
                            "message": text[:500], "data": None}
            if "ok" not in body:
                body = {"ok": not res.is_error, "error_code": None, "message": None, "data": body}
        except Exception as e:  # noqa: BLE001  (transport failure; reported to the model as data)
            body = {"ok": False, "error_code": "TOOL_TRANSPORT_ERROR", "message": str(e)[:300], "data": None}
        ms = round((time.perf_counter() - t0) * 1000)
        self.calls.append({"tool": tool, "args": args, "by": by, "ok": bool(body.get("ok")),
                           "error_code": body.get("error_code"), "ms": ms})
        if self.on_event:
            await self.on_event("tool_end", {"index": index, "tool": tool, "by": by, "ok": bool(body.get("ok")),
                                             "error_code": body.get("error_code"), "ms": ms,
                                             "summary": summarize(body)})
        return body


@asynccontextmanager
async def open_mcp(url: str, token: str):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                  timeout=httpx2.Timeout(30.0, read=60.0)) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield MCPSession(client)
