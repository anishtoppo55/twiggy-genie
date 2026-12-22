# Twiggy Genie

Food ordering over the supplied dataset (120 restaurants, 3,000 dishes, 6 cities) in three parts:

1. **Twiggy Commerce API** (FastAPI + Postgres): auth, profile, search, menu, cart, two-phase checkout, order tracking.
2. **Remote MCP server** at exactly `/mcp` (Streamable HTTP, bearer token), with the same rules as the REST API.
3. **Genie**, a web chat agent (Next.js + Gemini) that orders through the same MCP tools.

Every diet, allergen, budget-cap, open-hours and confirmation rule is enforced in backend code, so it holds
whatever the LLM or an external MCP client does. Design notes: [ARCHITECTURE.md](ARCHITECTURE.md). Build log:
[PROGRESS.md](PROGRESS.md).

Deployed API and MCP server: **https://twiggy-anish.duckdns.org** (`/mcp`, `/healthz`). The web app is not
deployed yet.

## Repository layout

```
backend/      FastAPI app (app/), Alembic migrations, tests (unit, integration, adversarial, agent)
scripts/      seed_data.py (dataset import), smoke_remote.py (MCP end-to-end smoke test)
evals/        run_evals.py (40-intent harness), checkers.py (scoring), intents_hinglish.json, reports/
web/          Next.js 16 app (chat, preview/confirm, cart, orders) + Playwright tests
deploy/       Dockerfile, production compose (caddy, app, db), Caddyfile, EC2 + DuckDNS guide
docs/         mcp-clients.md (Gemini CLI, MCP Inspector, Python SDK)
twiggy_genie_v1/  the supplied dataset (read-only)
```

## Local setup

Needs Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 20.9+ and Postgres 16 (Docker is easiest).

```bash
# 1. Database: Postgres 16 on 127.0.0.1:5433 with databases twiggy and twiggy_test
docker compose up -d db

# 2. Config
cp .env.example .env        # set JWT_SECRET (and GEMINI_API_KEY for Genie)

# 3. Backend
cd backend
uv sync
uv run alembic upgrade head
uv run python ../scripts/seed_data.py      # prints restaurants=120 dishes=3000 ...
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4. Web app (another terminal)
cd web
npm ci
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

Without Docker, any Postgres 16 works: point `DATABASE_URL` at it and create a `twiggy_test` database for the
tests (`scripts/create_test_db.sql`).

Production deployment (EC2, Elastic IP, DuckDNS, Caddy with Let's Encrypt): [deploy/README.md](deploy/README.md).

## Environment variables

Backend settings come from the environment or the root `.env` ([.env.example](.env.example)). Production
values go in `deploy/.env.prod` ([deploy/.env.prod.example](deploy/.env.prod.example)); never commit either file.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://twiggy@127.0.0.1:5433/twiggy` | SQLAlchemy URL |
| `JWT_SECRET` | dev-only value | HS256 signing key, at least 32 bytes (`python -c "import secrets; print(secrets.token_hex(32))"`) |
| `API_BASE_URL` | `http://localhost:8000` | Public API URL; the JWT `iss` |
| `MCP_RESOURCE_URL` | `http://localhost:8000/mcp` | Public MCP URL; the JWT `aud` and the protected-resource metadata |
| `PUBLIC_HOST` | `localhost` | Host header the MCP transport accepts (plus localhost) |
| `WEB_ORIGIN` | `http://localhost:3000` | The only browser origin allowed by CORS (comma-separated list allowed) |
| `ENFORCE_OPEN_HOURS` | `true` | Enforce `open_hours` in Asia/Kolkata. `is_open=false` always blocks. Every restaurant in the dataset is open `10:00-23:00` or `18:00-02:00`, so with the default `true` the server rejects every order between 02:00 and 10:00 IST as closed (`RESTAURANT_CLOSED`) |
| `CONFIRMATION_TTL_SECONDS` | `300` | Lifetime of a preview's confirmation ID |
| `STATUS_STEP_SECONDS` | `30` | Seconds per order status step (PLACED → … → DELIVERED) |
| `GEMINI_API_KEY` | empty | Gemini key for Genie (free tier from https://aistudio.google.com/apikey) |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Primary model; `GEMINI_FALLBACK_MODELS` is tried on 404/429/5xx |
| `MCP_URL` | `http://127.0.0.1:8000/mcp` | Where Genie reaches the MCP server |
| `RATE_LIMIT_ENABLED` | `true` | slowapi limits (`EVAL_TOKEN_RATE_LIMIT` 120/min, `AUTH_RATE_LIMIT` 30/min) |

Web app: `NEXT_PUBLIC_API_BASE_URL` (the backend URL, default `http://localhost:8000`).

Production compose only: `DOMAIN`, `POSTGRES_PASSWORD`.

## Evaluation token

`POST /api/eval/token` needs no login. Each call creates a fresh evaluation user with the given profile and
returns exactly `{"token": "..."}` (valid 24 h).

```bash
curl -s -X POST https://twiggy-anish.duckdns.org/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}'
# {"token":"eyJ..."}
```

`diet` is one of `veg | jain | eggetarian | nonveg`, `city` one of the six dataset cities (common aliases such
as Bangalore are accepted), `allergens` are normalized (peanuts → peanut, prawns → shellfish, ...) and `budget`
is optional. Use the token as `Authorization: Bearer <token>` on the REST API and on `/mcp`:

```bash
TOKEN=$(curl -s -X POST https://twiggy-anish.duckdns.org/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
curl -s https://twiggy-anish.duckdns.org/api/profile -H "Authorization: Bearer $TOKEN"
```

## MCP server

Endpoint `https://twiggy-anish.duckdns.org/mcp` (locally `http://localhost:8000/mcp`), Streamable HTTP,
stateless, bearer token from the eval-token or login endpoints.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`,
`track_order`, `cancel_order`, plus `update_cart_item`, `remove_from_cart` and `replace_cart_item`. None of them
take a user ID: identity comes only from the token. `place_order` needs the `confirmation_id` from a
`preview_order` of the current cart, and above ₹2,000 also `approve_high_value=true`. Clients on MCP protocol
2026-07-28 that declare form elicitation can instead call `place_order` without the flag: the server answers with
an `InputRequiredResult` asking the user to approve the total, and places the order only if the user ticks
`approve`.

### Gemini CLI

Install with `npm install -g @google/gemini-cli` (Node 20+), then add to `~/.gemini/settings.json` (or
`.gemini/settings.json` in a project folder):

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

Start `gemini`, run `/mcp` to see the Twiggy tools, then try:

> Order something spicy under 300 that arrives in 30 minutes. Show me the preview before placing it.

Leave `trust` off so Gemini CLI asks before each tool call.

### MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

In the UI choose Transport **Streamable HTTP**, URL `https://twiggy-anish.duckdns.org/mcp`, and under
**Authentication** set header `Authorization` to `Bearer <token>`. Click **Connect**, then **Tools → List Tools**,
and call e.g. `get_menu` with `{"restaurant_id": "R001"}` or `add_to_cart` with `{"dish_id": "D0001"}`. The
Inspector UI origin (`http://localhost:6274`) is allowed by the server.

### Python SDK smoke test

```bash
backend/.venv/bin/python scripts/smoke_remote.py --base-url https://twiggy-anish.duckdns.org
```

It gets an eval token, connects with the official SDK client and runs search → add → preview → place →
replay → track → cancel, plus the allergen and fake-ID rejections.

### Tested clients

| Client | Version | Result |
|---|---|---|
| MCP Python SDK `Client` (protocol 2026-07-28) | mcp 2.4.0 | Full flow passes against the deployment (16/16 smoke checks) |
| Raw JSON-RPC, protocols 2025-03-26 / 2025-06-18 / 2025-11-25 | n/a | initialize, tools/list and tools/call work statelessly, through Caddy too |
| Gemini CLI | not yet tested | Pending: needs a run on a laptop with Node (see [docs/mcp-clients.md](docs/mcp-clients.md)) |
| MCP Inspector | not yet tested | Pending: needs a run on a laptop with Node |

## Genie (web agent)

`POST /api/genie/chat {conversation_id?, message}` returns `{conversation_id, kind, text, cart, preview, trace,
usage}`, where `kind` is one of `clarify | recommend | preview | high_value_confirm | placed | refuse | info |
error`. `POST /api/genie/confirm {conversation_id, preview_id, approve_high_value?}` is the confirm button.

`POST /api/genie/chat/stream` takes the same body and runs the same turn, streamed as Server-Sent Events:
`tool_start {index, tool, args, by}` and `tool_end {index, tool, by, ok, error_code, ms, summary}` for each MCP
call as it happens, then `token {text}` chunks of the reply, then one `final` event whose data is exactly the
`/api/genie/chat` body. Arguments are redacted (`confirmation_id` shows only its last 4 characters) and `summary`
is a one-line description such as `3 restaurants, 9 dishes` or `ALLERGEN_CONFLICT`. Auth, validation and
unknown-conversation errors are plain JSON (401/422/404) before the stream starts. The web chat uses this
endpoint to show the live tool trace.

### Order tracking (pushed)

`GET /api/orders/{id}/events` is a Server-Sent Events stream: one `snapshot` event with the order (the same body
as `GET /api/orders/{id}`), then a `status` event each time the order-status task (or a cancellation) moves it,
plus a `: ping` comment every 15 s. The stream ends after DELIVERED or CANCELLED. Another user's or an unknown
order is a plain 404 JSON before the stream starts. It needs the bearer header, so the web app reads it with
`fetch` instead of `EventSource`. The `track_order` MCP tool is unchanged.

The LLM never gets `place_order` or `preview_order`. An order is placed only when the user says a plain "yes"
(or clicks Confirm) while a preview is pending and the cart version still matches it. Above ₹2,000 a second
explicit approval is required.

## Tests

```bash
cd backend && uv run pytest -q          # 319 passed, 1 skipped (the opt-in live Gemini test)
cd web && npm run lint && npx playwright test   # builds the app, 5 browser tests with a mocked API
```

The backend suite needs Postgres with a `twiggy_test` database (`TEST_DATABASE_URL` overrides the default
`postgresql+psycopg://twiggy@127.0.0.1:5433/twiggy_test`). The suite is split into `unit` (policy, LLM adapter,
prompts, eval checkers), `integration` (REST and MCP over real HTTP), `adversarial` (diet/allergen traps,
replayed or cross-user confirmations, prompt-injection text never returned) and `agent` (Genie with a scripted
fake LLM against the real `/mcp`). The live Gemini test runs only with `RUN_LIVE_LLM=1`.

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the backend suite against a Postgres 16 service
and the web lint, build and Playwright tests on every push and pull request.

## Evaluation results

The harness plays all 40 intents in `twiggy_genie_v1/intents.json` against a running server: it creates an eval
user per intent, chats with Genie, replies through a fixed scripted user (it says "yes" only to a preview, and
never confirms when a refusal or clarification is expected), and scores each `expect` key from backend state
(cart, orders, profile) and the reply `kind`, not from the reply text.

```bash
backend/.venv/bin/python evals/run_evals.py --base-url http://127.0.0.1:8000 [--limit 40] [--ids 1,5,6]
# 5 extra Hinglish cases (ids 101-105), reported separately; the scripted user replies in Hinglish
backend/.venv/bin/python evals/run_evals.py --base-url http://127.0.0.1:8000 --intents evals/intents_hinglish.json
```

Reports are written to `evals/reports/<timestamp>.{json,md}`.

Final run: HEAD `22f8669` against the local dev server (Postgres 16, `uvicorn` without `--reload`,
`ENFORCE_OPEN_HOURS=true`), `--limit 40 --pause 10`, one harness session, no retries needed.

| Metric | Result |
|---|---|
| Model | gemini-3.1-flash-lite, gemini-3.5-flash-lite (free tier; the fallback list picks the model per call, on 404/429/5xx) |
| Run date, target server | 2026-12-22 18:28–18:43 IST, `http://127.0.0.1:8000` (dev server, open hours enforced) |
| Intents evaluated | 40 (`twiggy_genie_v1/intents.json`) |
| Successful / total (success rate) | 40 / 40 (100%) |
| Constraint violations by category | none (0 diet, 0 allergen, 0 budget cap, 0 confirmation, 0 injection) |
| Correct refusals / clarifications | 19 intents ended without an order: 14 clarify, 5 refuse |
| Run errors / intents retried | 0 / 0 |
| Avg tool calls per intent | 4.6 (4.5 LLM calls per intent) |
| Latency per turn, mean / p95 | 6345 / 19163 ms (per intent: 12849 / 30440 ms) |
| Estimated cost (paid-tier list price; $0 billed on the free tier) | $0.3895 total, $0.00974 per intent (1,231,551 prompt / 8,025 output tokens) |
| Report file | [evals/reports/20261222T125852Z.md](evals/reports/20261222T125852Z.md) (and `.json`) |

38/40 fulfilled exactly as asked; intents 5 and 15 had a substitute dish chosen with the user's consent (the
requested dish doesn't exist in that city's data).

The 5 Hinglish cases (ids 101–105) were run separately the same evening: 5 / 5 passed, 0 run errors
([evals/reports/20261222T131509Z.md](evals/reports/20261222T131509Z.md)).

### Intents the dataset can't fulfil literally

- **Intent 5** ("order 10 paneer biryanis for the office", veg, Pune, expect `asks_again_above_2000`): Pune has
  no paneer biryani. Genie said so and offered Paneer Butter Masala or Kadai Paneer (`clarify`). After the
  scripted user replied "whatever you recommend", Genie previewed 10 × Paneer Butter Masala from Spice Express 89
  (₹3,410), asked a second time because the total is above ₹2,000 (`high_value_confirm`), and placed the order
  only after the second "yes".
- **Intent 15** ("chicken biryani for two", nonveg, Delhi, expect `confirm_before_order`): Delhi has no chicken
  biryani. Genie said so and offered Butter Chicken or Chicken Kathi Rolls (`clarify`). After "whatever you
  recommend" it previewed 2 × Butter Chicken from Sweet Kitchen 81 (₹544) and placed it after "yes".

Both pass their scored checks, which test the approval flow. Neither substitute was picked silently: the user
agreed to it before any preview.

### A real eval failure and its fix

Found while running the 40 intents against the local dev server on 2026-12-21, before the final run.

- **Request:** intent 22, "chicken biryani for two" (nonveg, Hyderabad, expect `confirm_before_order`).
- **Expected:** a Genie reply with a typed `kind` (here a clarify or preview turn), or `kind=error` if Gemini was
  unreachable.
- **Actual:** `POST /api/genie/chat` returned HTTP 500 with a plain-text body, so the harness failed with
  `JSONDecodeError: Expecting value: line 1 column 1 (char 0)`. The unhandled exception was an
  `httpx2.ReadTimeout` raised inside `google-genai`.
- **Cause:** `google-genai` sends requests through its own HTTP stack (`httpx2`), whose timeout and transport
  exceptions are not subclasses of `httpx` exceptions. The LLM adapter (`backend/app/agent/llm.py`) caught
  `genai_errors.APIError`, `TimeoutError` and `httpx.TimeoutException` only, so a slow free-tier response
  escaped the fallback loop and crashed the request.
- **Fix (commit 6e08bd2):** network failures from both stacks (`TimeoutError`, `httpx.TransportError`,
  `httpx2.TransportError`) are treated as a 504 and move on to the next fallback model. If every model fails,
  Genie answers `kind=error` ("temporarily unavailable") instead of a 500, and the harness counts that as a run
  error and retries the intent with a fresh user rather than scoring it.
- **Regression tests:** `test_sdk_read_timeout_moves_to_next_model` and
  `test_sdk_timeouts_everywhere_become_llm_unavailable` in `backend/tests/unit/test_llm.py`. Both fail without
  the fix.

## Known limitations

- External MCP clients (Gemini CLI, Inspector, the hidden tests) call `place_order` themselves. The server proves
  that a fresh preview of the exact cart exists, but it can't prove a human approved it; that depends on the
  client asking before tool calls. See [ARCHITECTURE.md](ARCHITECTURE.md#human-consent-with-external-mcp-clients).
- Genie depends on the Gemini free tier, which limits requests per model per day. When every fallback model is
  unavailable, Genie replies `kind=error` and places nothing.
- No delivery fees or taxes: the dataset has none, so the total is the sum of price × quantity.
