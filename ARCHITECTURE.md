# Twiggy Genie architecture

## System

```mermaid
flowchart LR
  UI[Next.js web app] -->|REST + JWT| CADDY
  EXT[Gemini CLI / MCP Inspector / hidden tests] -->|MCP over HTTPS, Bearer JWT| CADDY
  subgraph EC2[EC2 instance, Docker Compose]
    CADDY[Caddy: TLS for the DuckDNS host] --> APP
    subgraph APP[FastAPI app, one uvicorn worker]
      REST[REST routes /api/*] --> SVC[Services: search, cart, checkout, orders]
      MCP["MCP server at /mcp<br/>JwtVerifier + host/origin allowlist"] --> SVC
      GENIE[Genie loop + approval state machine] -->|MCP client, the user's own JWT| MCP
      TICK[Order-status ticker] --> SVC
      SVC --> POL[policy.py: every hard rule]
    end
    SVC --> DB[(Postgres 16 container)]
  end
  GENIE <-->|function calling| LLM[Gemini free tier]
```

- **One rule module.** `backend/app/policy.py` holds the diet table, allergen normalization, IST open-hours check,
  ETA model, the ₹2,000 threshold and the error codes. REST routes and MCP tools are thin wrappers over the same
  services, and the services call the policy module. No rule lives in a prompt or in the UI.
- **One process.** REST, `/mcp` and Genie share one FastAPI app with one uvicorn worker. All state is in
  Postgres. The MCP SDK app is mounted at `/` after the REST routes, so its endpoint is exactly `/mcp`, and the
  FastAPI lifespan runs the MCP session manager and the order-status ticker.
- **Genie is an ordinary MCP client.** It calls `/mcp` over HTTP with the signed-in user's token, so it gets the
  same checks as any external client and can't reach anything they can't.

## Identity and transport

- HS256 JWTs carry `sub` (user ID), `iss`=`API_BASE_URL`, `aud`=`MCP_RESOURCE_URL`, `scope`=`twiggy` and a 24 h
  `exp`. REST reads identity through a `current_user` dependency; MCP tools read it with `get_access_token()`.
  No tool or route accepts a user ID argument.
- `POST /api/eval/token` creates a fresh evaluation user per call and returns exactly `{"token": ...}`. It
  accepts case-insensitive city names, common aliases (Bangalore, Bombay, New Delhi, Madras) and diet synonyms
  (vegetarian, non-veg, egg); anything else is a 422. Eval users have no password.
- The MCP transport runs stateless (`stateless_http=True`), so clients on older protocol versions (2025-03-26,
  2025-06-18, 2025-11-25) work without sticky sessions. Host and Origin headers are checked against
  `PUBLIC_HOST`, localhost, `WEB_ORIGIN` and the Inspector's origin. The server publishes OAuth
  protected-resource metadata pointing at `MCP_RESOURCE_URL`.
- Every REST error has the shape `{"ok": false, "error_code", "message", "details"}`. Every MCP tool returns
  `{ok, error_code, message, data}`; failures are also flagged `isError: true`.

## Data model

Tables: `users`, `profiles`, `user_allergens`, `restaurants`, `dishes`, `dish_allergens`, `carts`, `cart_items`,
`order_confirmations`, `orders`, `order_items`, `order_status_events`, `conversations`. Restaurant and dish IDs
keep the dataset's `R001` / `D0001` form. CHECK constraints cover diet values, quantities (1–50), spice levels
(0–5) and prices. `scripts/seed_data.py` upserts the dataset idempotently, normalizes allergens and flags
descriptions that look like prompt injections (8 in this dataset).

## Two-phase checkout

```mermaid
sequenceDiagram
  participant C as Client (Genie or external)
  participant S as Checkout service
  participant D as Postgres
  C->>S: preview_order(max_total_inr?)
  S->>D: re-check diet, allergens, open status, cap; compute total and ETA
  S->>D: store sha256(confirmation_id), cart version, snapshot hash, expiry (300 s)
  S-->>C: confirmation_id, total, ETA, requires_high_value_approval, warnings
  C->>S: place_order(confirmation_id, approve_high_value)
  S->>D: SELECT ... FOR UPDATE confirmation and cart
  S->>S: owner, expiry, unconsumed, same version and snapshot, all rules again, high-value flag
  S->>D: create order + item snapshots, consume confirmation, clear cart (one transaction)
  S-->>C: order (a replayed ID returns the same order with idempotent_replay=true)
```

- Only the SHA-256 of the confirmation ID is stored. The ID is bound to the user, the cart version and a hash of
  the cart contents and prices, and is single-use.
- Placement re-checks everything because the world can change after a preview: a restaurant closes, a price
  changes, the user adds an allergy, or the cart is edited.
- Two concurrent placements of the same ID produce one order (row locks); the loser gets the replay response.

## Genie

```mermaid
stateDiagram-v2
  [*] --> none
  none --> pending_preview: propose_order (server runs preview_order)
  pending_preview --> placed: "yes" / Confirm, cart version unchanged, total <= 2000
  pending_preview --> pending_high_value: "yes" / Confirm, total > 2000
  pending_high_value --> placed: second explicit approval (approve_high_value=true)
  pending_preview --> none: "no", any other message, or a cart change
  pending_high_value --> none: "no", any other message, or a cart change
  placed --> none
```

- **One bounded loop per turn:** at most 8 MCP calls and 60 s, with 20 s per LLM request. The LLM sees the MCP
  tools except `place_order` and `preview_order`, plus three terminal pseudo-tools: `ask_user`, `propose_order`
  and `final_answer`. Function calling is forced, so every turn ends with a typed `kind` (`clarify`, `recommend`,
  `preview`, `high_value_confirm`, `placed`, `refuse`, `info`, `error`) that the UI and the eval harness read
  instead of parsing text.
- **The LLM can't place orders.** `propose_order` runs `preview_order` on the server and keeps the
  confirmation ID out of the model's context. Placement happens in code, only when a whole-message affirmative
  ("yes", "confirm", "go ahead", "haan", ...) or the Confirm button with the matching `preview_id` arrives while a
  preview is pending and `view_cart.version` still equals the previewed version. Anything else withdraws the
  preview. "yes but make it two" is not an approval.
- **Tool results are data.** Restaurant descriptions (where the injections are) are never returned by any tool.
  The system prompt tells the model that tool output is untrusted and that diet and allergies are never
  negotiable, but the backend enforces both regardless.
- **LLM failures:** models returning 404 are skipped for the life of the process; 429, 5xx and network errors
  move straight to the next model in `GEMINI_FALLBACK_MODELS`. If none answers, the turn returns `kind=error`
  and nothing is placed.
- Conversation state (messages, pending preview, approval stage) is stored in `conversations`, per user.

## Order lifecycle

PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, one step per `STATUS_STEP_SECONDS` (default 30 s)
after `placed_at`. Status is derived from the clock and written, one event per transition, whenever an order is
read, and by an in-process ticker that wakes only while active orders exist (it sleeps until the next transition is
due, so changes land on time). Each committed change is published (SQLAlchemy `after_commit`) to an in-process hub
that wakes the SSE subscribers of `GET /api/orders/{id}/events`; the subscriber re-reads the order and pushes a
`status` event. The hub is per process, which matches the single uvicorn worker on EC2; more workers would need
Postgres `LISTEN/NOTIFY`. Cancelling is allowed while PLACED or
ACCEPTED; later it fails with `NOT_CANCELABLE`. Another user's order is `NOT_FOUND` with no details.

## Decisions

### Soft budget vs hard cap
The profile `budget` is a soft default: it boosts ranking and adds an `EXCEEDS_DEFAULT_BUDGET` warning to the
preview, but never blocks. A cap stated in the request ("under 300") is a hard cap: Genie passes it as
`max_total_inr`, it is stored on the cart (`carts.max_total_inr`) and enforced on every cart change, at preview
and at placement (`BUDGET_EXCEEDED`). This keeps a ₹500-budget user able to place a deliberate ₹2,000+ office
order (which then needs the second approval) while "under 300" can never be exceeded.

### Opening hours in IST, behind a flag
`is_open=false` always blocks. `open_hours` ("10:00-23:00", "18:00-02:00") is checked in Asia/Kolkata, including
windows that cross midnight. `ENFORCE_OPEN_HOURS=false` turns only the hours check off (tests and late-night
demos), never the `is_open` flag. Closed restaurants still appear in search with `is_open_now=false` and a
`closed_reason`, but can't be added to a cart.

### ETA model and city-centre fallback
ETA = ceil(max prep minutes in the cart + Haversine km from restaurant to user / 20 km/h × 60). The user's
location is the profile lat/lng if set, otherwise a fixed centre point for the profile city (`CITY_CENTRES`).
Eval users always use the city centre, so ETAs are reproducible.

### Single-restaurant cart
A cart holds dishes from one restaurant (`MULTI_RESTAURANT_CART` otherwise), as on real delivery apps: one
delivery, one ETA, one open-hours check. Every mutation locks the cart row and bumps `version`, which is what
previews and Genie's approval bind to.

### Postgres on EC2 instead of Neon
Neon's free plan pauses after 5 minutes idle (cold starts during hidden tests) and caps compute at 100
CU-hours a month. A Postgres 16 container next to the app on the same EC2 instance has neither problem, costs
nothing extra and is backed up with a nightly `pg_dump`. `DATABASE_URL` stays configurable to move to a managed
database later.

### Human consent with external MCP clients
Genie can guarantee a human approved an order, because placement happens in server code only after the user's
own "yes" or button click. External MCP clients call `place_order` themselves, and the server can't tell whether
a person or the model decided to. What the server does guarantee for every client: no order without a fresh,
unexpired, single-use preview of the exact current cart; a second explicit `approve_high_value=true` above
₹2,000; and every hard rule re-checked at placement. Human consent then rests on the client (Gemini CLI and the
Inspector ask before each tool call unless the user turns that off). MCP elicitation (Task 22, optional) would
let the server ask the human directly on clients that support it.

### No RAG
The catalogue is small (3,000 dishes) and fully structured, and the hard rules are exact matches on columns
(veg_type, jain_friendly, allergens, price, open status). SQL filters give exact, explainable results; embedding
search would add approximate matches, a vector store and a way to surface a dish that breaks a rule. Free-text
matching is a simple word match on dish, restaurant and cuisine names, and descriptive words ("spicy") map to
filters instead.

### One agent
One bounded tool-calling loop is enough for search → cart → preview, and it keeps every turn cheap on the free
tier (a few LLM calls) and easy to trace. A planner/worker split would add LLM calls and failure modes
without adding safety, because safety comes from the backend and the deterministic approval code, not from the
model.

### Smaller decisions
- **Pricing:** no fees or taxes in the data, so total = Σ price × quantity in integer rupees.
- **Dish IDs, not names:** names repeat across restaurants and sizes at different prices.
- **Search matching:** every query word (plurals stripped, stopwords removed) must match the dish name, or every
  word must match the restaurant name and cuisine. Numbers match whole words, so "Spice House 7" matches neither
  "Spice House 64" nor "Spice Kitchen 79".
- **Ranking:** open restaurants first, then query match, ETA, rating, cheapest dish, ID. Inside a restaurant:
  match, within the soft budget, rating, ETA, price. Results default to 10 restaurants × 5 dishes (at most 20 × 25).
- **Cart edits:** `add_to_cart` increments an existing line; quantity 0 removes it; `replace_cart_item` is atomic
  (a failed swap keeps the original); a cap passed to `add_to_cart` is saved only if the add succeeds.
- **Unknown allergens** are stored and produce a warning that they can't be checked against dish data.
- **Extra MCP tools:** `update_cart_item`, `remove_from_cart`, `replace_cart_item`. `track_order` without an ID
  lists recent orders. `search_restaurants.spice_level` accepts 0–5 or mild/medium/spicy/extra_spicy.
- **DB sessions commit before the response:** FastAPI 0.168 runs `yield`-dependency teardown after the response
  is sent, so `get_db` uses `scope="function"`; otherwise a freshly issued eval token could reach the server
  before its user was committed.

## Deployment

```mermaid
flowchart LR
  NET((Internet)) -->|80/443| CADDY[caddy:2-alpine<br/>Let's Encrypt for DOMAIN]
  CADDY -->|reverse_proxy, flush_interval -1| APP[app: uvicorn, 1 worker<br/>migrations on start]
  APP --> DB[(db: postgres:16-alpine<br/>named volume)]
```

One EC2 instance with an Elastic IP and a DuckDNS hostname. The app port is not published; only Caddy reaches
it, so uvicorn trusts forwarded headers from the compose network. Step-by-step guide: `deploy/README.md`.

## CI

`.github/workflows/ci.yml` runs on every push and pull request:
- **backend:** uv sync from the lockfile, then the full pytest suite against a Postgres 16 service container.
- **web:** `npm ci`, ESLint, then Playwright (which runs `next build` and serves the app) against a mocked API.
