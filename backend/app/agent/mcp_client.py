"""Genie's MCP client: the agent reaches commerce only through the same /mcp tools external clients use."""

import json
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class MCPSession:
    def __init__(self, client: Client):
        self._client = client
        self.calls: list[dict[str, Any]] = []
        self._tools = None

    async def list_tools(self):
        if self._tools is None:
            self._tools = (await self._client.list_tools()).tools
        return self._tools

    async def call(self, tool: str, args: dict[str, Any], by: str = "agent") -> dict[str, Any]:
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
        return body


@asynccontextmanager
async def open_mcp(url: str, token: str):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                  timeout=httpx2.Timeout(30.0, read=60.0)) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield MCPSession(client)
