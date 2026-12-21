# Connecting MCP clients to Twiggy

Endpoint: `https://twiggy-anish.duckdns.org/mcp` (Streamable HTTP, bearer token).

## 1. Get a token

```bash
TOKEN=$(curl -s -X POST https://twiggy-anish.duckdns.org/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
echo "$TOKEN"
```

Each call creates a fresh evaluation user with that profile. Tokens last 24 hours.

## 2. Gemini CLI

Install (needs Node 20+): `npm install -g @google/gemini-cli`

Add to `~/.gemini/settings.json` (or `.gemini/settings.json` in a project folder):

```json
{
  "mcpServers": {
    "twiggy": {
      "httpUrl": "https://twiggy-anish.duckdns.org/mcp",
      "headers": { "Authorization": "Bearer PASTE_TOKEN_HERE" },
      "timeout": 30000
    }
  }
}
```

Start `gemini`, run `/mcp` to see the 11 Twiggy tools, then try:

> Order something spicy under 300 that arrives in 30 minutes. Show me the preview before placing it.

Gemini CLI asks before each tool call (leave `trust` off). The server rejects any `place_order` without a
valid preview `confirmation_id`, whatever the model does.

## 3. MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

In the UI: Transport **Streamable HTTP**, URL `https://twiggy-anish.duckdns.org/mcp`, then under
**Authentication** set header `Authorization` to `Bearer <token>`. Click **Connect**, open **Tools**,
**List Tools**, and call e.g. `get_menu` with `{"restaurant_id": "R001"}` or `add_to_cart` with
`{"dish_id": "D0001"}`.

The Inspector UI runs on `http://localhost:6274`, an origin the server already allows.

## 4. Python SDK (scripted)

```bash
backend/.venv/bin/python scripts/smoke_remote.py --base-url https://twiggy-anish.duckdns.org
```

## Tested clients

| Client | Version | Result |
|---|---|---|
| MCP Python SDK `Client` (protocol 2026-07-28) | mcp 2.4.0 | full flow passes (16/16 smoke checks) |
| Raw JSON-RPC, protocols 2025-03-26 / 2025-06-18 / 2025-11-25 | n/a | initialize, tools/list, tools/call work statelessly |
| Gemini CLI | _to fill in_ | _to fill in_ |
| MCP Inspector | _to fill in_ | _to fill in_ |
