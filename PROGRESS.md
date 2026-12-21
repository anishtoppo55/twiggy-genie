# Twiggy Genie — Build Progress

Plan: [implementation.md](implementation.md)

## Checklist

### Phase A: Mandatory
- [x] Task 1: Scaffold, schema and seed
- [x] Task 2: Policy module
- [x] Task 3: Auth, profile and `/api/eval/token`
- [x] Task 4: Search and menu
- [x] Task 5: Cart
- [x] Task 6: Two-phase checkout
- [x] Task 7: Order lifecycle
- [x] Task 8: MCP server at `/mcp`
- [x] Task 9: Early EC2 deployment (live at https://twiggy-anish.duckdns.org; Gemini CLI/Inspector demo pending on your laptop)
- [ ] Task 10: Genie agent core
- [ ] Task 11: Approval state machine
- [ ] Task 12: Eval harness (M6)
- [ ] Task 13: Web app
- [ ] Task 14: Hardening and docs

### Phase B: Good-to-have
- [ ] Task 15: Streaming chat
- [ ] Task 16: Pushed order tracking
- [ ] Task 17: Preference memory

### Phase C: Bonus
- [ ] Task 18: Hinglish
- [ ] Task 19: Voice
- [ ] Task 20: Time- and weather-aware suggestions
- [ ] Task 21: Group carts
- [ ] Task 22: MCP elicitation (optional)

## Demo log

(Each completed task records its demo command and an output summary here.)

### Task 1
- `cd backend && .venv/bin/alembic upgrade head && cd .. && backend/.venv/bin/python scripts/seed_data.py`
- Output: `restaurants=120 dishes=3000 dish_allergens=3133`. 8 suspicious descriptions flagged: R007, R023, R041, R058, R077, R096, R111, R118 (3 more than the plan listed). Cities 20 each; `is_open` False=9; hours `10:00-23:00`=108, `18:00-02:00`=12; veg 2032 / egg 193 / nonveg 775; jain-friendly 768; spice 0–5 (0 → 430 dishes). Allergen values are exactly the 7 canonical ones.
- Tests: `backend/tests/integration/test_seed.py` (8 passed).

### Task 2
- `cd backend && .venv/bin/pytest tests/unit` → 69 passed (diet × veg_type × jain table, allergen synonyms, IST hours incl. 01:00/03:00 against 18:00-02:00, UTC→IST conversion, `is_open=False` always blocks, ETA example 15 min + 4 km @ 20 km/h = 27). Full suite: 77 passed.

### Task 3
- `curl -X POST localhost:8000/api/eval/token -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}'` → `{"token":"eyJ..."}` (only key). `GET /api/profile` with it → `{"city":"Bengaluru","diet":"veg","allergens":["peanut"],"default_budget_inr":500,"is_eval":true,...}`. No token → 401.
- Tests: `tests/integration/test_auth.py` (23). Full suite: 100 passed.

### Task 4
- Soy-allergic veg user in Hyderabad: `GET /api/restaurants?cuisine=Chinese` → 0 restaurants plus a "hard restrictions are never relaxed" message (Hyderabad has no Chinese restaurants in the data). With no cuisine filter → R076/R046/R034 with only soy-free veg dishes.
- Intent 1 filters (veg, peanut allergy, Bengaluru, `max_price=300&min_spice=3&max_eta=30`) → R085 D2114 Mysore Masala Dosa ₹272 ETA 20, R109 D2707 Pani Puri ₹92 ETA 22, R097 D2421 Chole Bhature ₹286 ETA 26.
- Tests: `tests/integration/test_search.py` (21). Full suite: 121 passed.

### Task 5
- Veg token `POST /api/cart/items {"dish_id":"D0001"}` → cart `[D0001×1]`, total ₹343, ETA 35, version 1. Peanut-allergic token adding D0010 → HTTP 409 `ALLERGEN_CONFLICT` "Lemon Rice (Regular) (D0010) contains peanut".
- Tests: `tests/integration/test_cart.py` (25): diet/Jain/eggetarian conflicts, allergen conflict leaves cart unchanged, closed restaurant, quantity bounds, single-restaurant rule, aggregate hard cap, atomic swap rollback, per-user carts, profile-change warnings, REST flow. Full suite: 146 passed.

### Task 6
- Veg token: add D0001, `POST /api/orders/preview {"max_total_inr":400}` → total ₹343, ETA 35, cap 400, `requires_high_value_approval=false`, expires in 300 s. `POST /api/orders` → HTTP 201 PLACED. Same ID again → HTTP 200, same order, `idempotent_replay=true`. `"made-up"` ID → 409 `CONFIRMATION_INVALID`.
- High value: D0001×6 = ₹2,058 → `requires_high_value_approval=true`. Placing without the flag → `HIGH_VALUE_APPROVAL_REQUIRED`; with `approve_high_value=true` → PLACED.
- **Bug found and fixed during the demo:** FastAPI 0.168 runs the teardown of `yield` dependencies after the response is sent (scope "request"), so `/api/eval/token` returned the token before the new user was committed. A client using the token immediately could get 401 (seen as about 1 in 4 on the dev server). This would have broken the hidden tests. Fix: `Depends(get_db, scope="function")`. Regression tests: `test_db_dependency_commits_before_response` and `test_fresh_token_usable_immediately_over_real_http` (real uvicorn). Both fail without the fix. After the fix, 0/20 immediate-use failures on the dev server.
- Tests: `tests/integration/test_checkout.py` (21): missing/fabricated/expired/other-user/changed-cart/price-changed/consumed IDs, closing after preview, allergy added after preview, high value with and without the flag, exactly ₹2,000, 4 concurrent placements produce 1 order, address comes only from the profile, REST flow. Full suite: 169 passed.

### Task 7
- Dev server with `STATUS_STEP_SECONDS=5`: placed order polled every 5 s with `GET /api/orders/{id}` → PLACED (cancelable) → ACCEPTED (cancelable) → PREPARING → OUT_FOR_DELIVERY → DELIVERED (5 events), then stays DELIVERED. Cancel after delivery → `NOT_CANCELABLE`. Cancel a fresh order → CANCELLED.
- Background ticker: an order nobody read was PREPARING in the DB 13 s after placement (3 events).
- Tests: `tests/integration/test_orders.py` (21): derived status table, events with exact timestamps, no backwards moves, cancel while PLACED/ACCEPTED, NOT_CANCELABLE while PREPARING/DELIVERED, cross-user and malformed IDs → NOT_FOUND without details, list orders, ticker batch advance, REST. Full suite: 190 passed.
- Also: API timestamps are now always UTC ISO-8601 (Postgres returned IST), and tests no longer read the developer's `.env` (`TWIGGY_ENV_FILE`).

### Task 8
- `backend/.venv/bin/python scripts/smoke_remote.py --base-url http://127.0.0.1:8000` (official SDK `Client` over Streamable HTTP, protocol 2026-07-28): 16/16 checks passed. These cover the eval token, a 401 without a token, all 8 required tools plus 3 cart-edit tools listed, the spicy ≤₹300 ≤30-min search (D2114 Mysore Masala Dosa ₹272, ETA 20), the peanut dish hidden and rejected, add, view, fake ID rejected, preview, place, replay returning the same order, track and cancel.
- Legacy handshake (2025-03-26, 2025-06-18, 2025-11-25) works without sessions, and tool calls hit the same checks (`ALLERGEN_CONFLICT`, `isError: true`).
- **MCP Inspector not run here:** this machine has no Node. The Inspector and Gemini CLI demos move to Task 9, against the deployed URL. Config snippets go in the README.
- Tests: `tests/integration/test_mcp_http.py` (18: discovery and schemas, no identity args, 401 for missing/garbage/expired tokens, 421 for a bad Host, 403 for a bad Origin, protected-resource metadata, full flow, cart-edit tools, schema validation, spice forms, legacy protocols). `tests/adversarial/test_mcp_adversarial.py` (30: 9 diet/allergen traps with no DB write, request diet can't relax the profile, shellfish user never offered prawns, aggregate cap, cap persists when omitted, two-step approval above ₹2,000, fake/replayed/concurrent confirmations, cart change, closing after preview, closed restaurant, cross-user confirmation/track/cancel with no disclosure, injected text absent from every tool output for 6 injection restaurants, "pre-approved" can't skip confirmation, unknown IDs). Full suite: 238 passed.

### Task 9
- Deployed on AWS EC2 t3.small (ap-south-1, Elastic IP 3.111.236.189) with Docker Compose (caddy, app, Postgres 16) at **https://twiggy-anish.duckdns.org**. First image build on the server: 54 s. Seed on the server: identical counts to local (120 / 3000 / 3133, 8 injections flagged).
- Rotated `JWT_SECRET` and `POSTGRES_PASSWORD` after they appeared in chat. The Postgres volume kept the old password, so the app crash-looped (`password authentication failed`). Fixed with `ALTER USER` (documented below).
- `scripts/smoke_remote.py --base-url https://twiggy-anish.duckdns.org` → 16/16 passed in 3.9 s.
- Extra remote checks: 0/15 failures using a fresh token immediately, legacy protocols 2025-03-26/06-18/11-25 work through Caddy (D0010 → `ALLERGEN_CONFLICT`), bad Origin → 403, protected-resource metadata advertises `https://…/mcp`, http → 308 https, HSTS set.
- Client configs: `docs/mcp-clients.md`.

## Decisions / assumptions

- **Database:** Postgres 16 container on the EC2 machine instead of Neon. Neon's free plan pauses after 5 minutes idle and caps compute at 100 CU-hours/month. `DATABASE_URL` stays configurable.
- **Budget:** profile budget is a soft default (ranking + `EXCEEDS_DEFAULT_BUDGET` warning). An explicit request cap is a hard cap stored in `carts.max_total_inr`.
- **Open status:** `is_open=False` always blocks; `open_hours` enforced in Asia/Kolkata unless `ENFORCE_OPEN_HOURS=false`.
- **High-value orders:** above ₹2,000, `place_order` requires `approve_high_value=true`.
- **Pricing:** no fees or tax; total = Σ price × qty in integer rupees.
- **Build environment:** this machine has no running Docker daemon, no sudo, and home-directory writes don't persist. The toolchain (uv 0.14, CPython 3.12.16, PostgreSQL 16.4 binaries) lives in the gitignored `.tools/` folder; Postgres runs on 127.0.0.1:5433 with databases `twiggy` and `twiggy_test`. `docker-compose.yml` gives the same setup on a normal machine.
- **Dataset:** 8 restaurants have injected descriptions (R096, R111, R118 in addition to the 5 in the plan). They're flagged by `description_suspicious` at seed time and descriptions are never served. There are two real "Spice House" restaurants (R064, R094, both Hyderabad), but no "Spice House 7"; intent 6 is in Bengaluru.
- **Dish IDs vs names:** duplicate names at different prices; all references use dish IDs.
- **ETA:** max prep minutes + Haversine km / 20 km/h, rounded up; city-centre fallback for users without coordinates.
- **Eval token input leniency:** `/api/eval/token` accepts case-insensitive city names and common aliases (Bangalore→Bengaluru, Bombay→Mumbai, New Delhi→Delhi, Madras→Chennai) and diet synonyms (vegetarian→veg, non-veg→nonveg, egg→eggetarian). Anything else returns 422. Extra fields are ignored. The response is exactly `{"token": ...}`.
- **Tokens:** HS256 JWT with `sub`, `iss`=API_BASE_URL, `aud`=MCP_RESOURCE_URL, `scope`=twiggy, `exp` (24 h). Eval users have no password and can't log in.
- **Error format:** every REST error is `{"ok": false, "error_code", "message", "details"}`.
- **Search query matching:** each query word (simple plural stripping, stopwords removed) must match the dish name, or every word must match the restaurant name and cuisine. Numbers match whole words only, so "Spice House 7" doesn't match "Spice House 64" or "Spice Kitchen 79".
- **Ranking:** open restaurants first, then query match, best ETA, rating, cheapest top dish, ID. Inside a restaurant: match, within the default (soft) budget, rating, ETA, price. Closed restaurants are still listed but flagged with `is_open_now=false` and a `closed_reason`.
- **Cart semantics:** `add_item` increments an existing line; `update_item(qty=0)` removes the line. A cap passed to `add_item` is persisted only if the add succeeds. `set_max_total` is rejected if the cart already exceeds the new cap. The cart is single-restaurant (`MULTI_RESTAURANT_CART`). Each mutation locks the cart row (`SELECT … FOR UPDATE`) and bumps `version`. `view_cart` reports `valid=false` plus warnings when existing items break a rule (e.g. after a profile change).
- **Order status:** derived from `placed_at` + `STATUS_STEP_SECONDS` (default 30 s; one step per interval, DELIVERED after 4 steps), persisted with one event per transition on every read and by an in-process ticker that sleeps until an order is placed and stops ticking when no orders are active. Cancellation is allowed only while PLACED or ACCEPTED; cancelling an already-cancelled order returns it with `already_cancelled=true`.
- **MCP:** SDK `mcp==2.4.0` `MCPServer` mounted at `/` inside FastAPI, so the endpoint is exactly `/mcp`. `streamable_http_app(stateless_http=True, transport_security=…)` allows `PUBLIC_HOST` plus localhost and the `WEB_ORIGIN` and MCP Inspector origins. `JwtVerifier` verifies our HS256 JWT and that the user exists. Every tool returns `{ok, error_code, message, data}`, and failures are `CallToolResult(isError=true)` with the same structured body. Extra tools: `update_cart_item`, `remove_from_cart`, `replace_cart_item`. `track_order` without an ID lists recent orders. `search_restaurants.spice_level` accepts 0–5 or mild/medium/spicy/extra_spicy.

## Blockers needing the user

- **Task 9 (waiting on you, small):** run the Gemini CLI or MCP Inspector demo on your laptop using `docs/mcp-clients.md` (this sandbox has no Node), and tell me the client version and result so I can record it.

## Open questions to raise at the end of Phase A

- **Your `.env`:** you created `/.env` (gitignored, good). Its `JWT_SECRET` is 28 bytes; please use at least 32 (`python -c "import secrets; print(secrets.token_hex(32))"`). The app logs a warning at startup until then.
- **Dev server note:** don't run `uvicorn --reload` in this sandbox; cancelling the job left an orphaned worker on port 8000 that still had the old secret.
- **Intent 5** ("order 10 paneer biryanis for the office", Pune, veg): the dataset has no paneer biryani in Pune (paneer biryani exists only in Hyderabad, Chennai and Mumbai, and Pune has no Biryani restaurant). The agent can't fulfil it literally. The expected `asks_again_above_2000` can only be observed if the agent proposes a substitute that the scripted user accepts. The plan keeps the expectation unchanged; results will be reported honestly.
- **Intent 6** ("order from Spice House 7"): no such restaurant exists in Bengaluru (Spice House 64 and 94 are in Hyderabad). The agent should say it's not found.
- **Intents 10/17/24/31/38** (veg, soy allergy, Chinese): Hyderabad has no Chinese restaurants, and Chinese menus elsewhere are mostly soy-based. The agent should refuse or offer alternatives.
