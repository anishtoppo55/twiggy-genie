"""Helpers for driving the real /mcp endpoint over HTTP with the official SDK client."""

import json
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def mcp_client(base_url: str, token: str | None, **client_kwargs):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=120.0)) as http:
        async with Client(streamable_http_client(f"{base_url}/mcp", http_client=http), **client_kwargs) as client:
            yield client


async def call(client: Client, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call a tool and return its envelope ({ok, error_code, message, data}) plus is_error."""
    res = await client.call_tool(tool, args or {})
    body = res.structured_content
    if body is None:
        body = json.loads(res.content[0].text)
    return {**body, "is_error": bool(res.is_error), "_text": "".join(getattr(c, "text", "") for c in res.content)}


def eval_token(base_url: str, **profile) -> str:
    import httpx

    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru"} | profile
    r = httpx.post(f"{base_url}/api/eval/token", json=payload, timeout=30)
    r.raise_for_status()
    return r.json()["token"]
