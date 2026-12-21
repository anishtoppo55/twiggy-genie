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
- [x] Task 10: Genie agent core
- [x] Task 11: Approval state machine
- [ ] Task 12: Eval harness (M6)
- [x] Task 13: Web app (local; Vercel deploy pending)
- [x] Task 14: Hardening and docs (README, ARCHITECTURE.md, CI done; pending: README eval metrics table and intents 5/15 framing in the deferred Task 12 eval step, evals against the deployment and the live walkthrough in the redeploy step)

### Phase B: Good-to-have
- [x] Task 15: Streaming chat
- [x] Task 16: Pushed order tracking
- [x] Task 17: Preference memory

### Phase C: Bonus
- [x] Task 18: Hinglish (live run of the 5 Hinglish cases deferred to the Task 12 eval step)
- [x] Task 19: Voice (real-microphone check in Chrome/Edge deferred to the live walkthrough)
- [x] Task 20: Time- and weather-aware suggestions (live Genie wording check deferred to the Task 12 eval step)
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

### Tasks 10 + 11
- Live Gemini (`gemini-3.5-flash-lite`, free tier) through `POST /api/genie/chat` on the dev server, intent 1 profile: the agent called search_restaurants ×2, add_to_cart (with `max_total_inr=300`) and preview_order. Result `kind=preview`: D2724 Pav Bhaji ₹92, ETA 28 min, no peanuts; 14.6k prompt / 187 output tokens; 7.3 s. Then "yes" gave `kind=placed` in 90 ms (view_cart + place_order, no LLM call).
- Live intent 11 ("make it two", empty cart): view_cart, then `kind=clarify` "Your cart is currently empty. Which dish would you like to order two of?"
- Live intent 3 (shellfish allergy, "I want prawn curry"): `kind=refuse` explaining the allergy, offering fish dishes found by search.
- **Failures found and fixed on live runs:**
  1. The model put "spicy" in `query`, matched no dish names, then relaxed the user's ETA and price limits (one run took 6 searches and picked a ₹350/45 min fallback before landing on a valid dish). Fix: descriptive words are ignored in `query`; an empty result says the query was the cause; the prompt says never to loosen stated limits. Regression tests: `test_descriptive_query_words_ignored`, `test_query_miss_explains_itself`.
  2. Turns timed out at 45 s. Your `.env` model `gemini-2.5-flash` is retired (404), and free-tier models often returned 503. The retry loop slept on one model and the SDK had no request timeout. Fix: 404 models are skipped permanently, 429/5xx move straight to the next model, 20 s per-request timeout, 60 s turn budget. Tests: `tests/unit/test_llm.py`.
- Tests: `tests/agent/test_genie.py` (44, scripted fake LLM against the real /mcp). Covers: place_order/preview_order never exposed to the LLM, preview then yes, yes with no preview, no after preview, "yes but make it two" isn't approval, a cart edit after preview forces a new preview, ₹2,000+ needs two approvals and the second can be declined, the model calling place_order is blocked, tool errors fed back, propose failure fed back, tool-call budget, unknown tools rejected, history persists, conversation isolation, REST chat/confirm with wrong preview_id / other user / no token. Opt-in live test: `RUN_LIVE_LLM=1 pytest tests/agent/test_genie_live.py`. Full suite: 288 passed.

### Task 13
- Next.js 16.5.3 + TypeScript + Tailwind app in `web/`: `lib/api.ts` (typed REST client), `components/AuthScreen.tsx` (signup/login and a quick test-user button via `/api/eval/token`), `components/GenieApp.tsx` (chat with a collapsible tool trace, preview card with Confirm/Cancel and the second ₹2,000+ approval, cart panel from backend values, orders with polling and Cancel), `components/Root.tsx`, `app/page.tsx`.
- `cd web && npm run lint` → clean. `npx playwright test` (builds with `next build`, serves on :3100, API mocked with `page.route`) → 3 passed: full chat → preview → trace → confirm → order PLACED with Cancel; Confirm disabled when the cart version changed after the preview; ₹2,000+ order needs a second explicit approval.
- Fixed a test bug: `getByText("Total · ETA 28 min")` matched both the chat preview card and the cart panel; it is now scoped to the chat `section`.
- Not done here: Vercel deployment (needs your account; done with you later).

### Task 14
- `README.md`: local setup, env vars table, eval-token curl, MCP client configs (Gemini CLI, Inspector, Python SDK smoke, copied from `docs/mcp-clients.md`), tested clients, tests and CI, eval harness usage, known limitations, and one real eval failure with its fix (intent 22: `/api/genie/chat` HTTP 500 on `httpx2.ReadTimeout`, fixed in 6e08bd2 with two regression tests).
- `ARCHITECTURE.md`: system, checkout sequence, Genie approval state machine and deployment diagrams (Mermaid), identity/transport, data model, order lifecycle, and the decisions (soft budget vs hard cap, IST hours flag, ETA and city-centre fallback, single-restaurant cart, Postgres on EC2, external-client consent limit, no RAG, one agent, and smaller ones such as search matching and ranking).
- `.github/workflows/ci.yml`: `backend` job (uv 0.14.0, `uv sync --frozen`, `pytest -q` against a `postgres:16-alpine` service with `TEST_DATABASE_URL`) and `web` job (Node 26, `npm ci`, lint, Playwright chromium, `npx playwright test`, which runs `next build`). Not run on GitHub: no remote exists yet. Checked locally: YAML parses, `uv lock --check --offline` → lockfile consistent.
- Placeholders left for the deferred Task 12 eval step: the README metrics table (every value `_pending final eval run_`) and the "Intents the dataset can't fulfil literally" section for intents 5 and 15. The earlier 20261221T151843Z / 20261221T171559Z reports are not cited as results (the 6e08bd2 scoring fix invalidates them).
- Hardening: no extra code change was needed; the checks below all pass.
- `cd backend && .venv/bin/pytest -q` → 305 passed, 1 skipped (live Gemini test). `cd web && npm run lint` → clean; `npx playwright test` → 3 passed.
- Pending: evals against the deployment and the live walkthrough on the public URLs (redeploy step; the server runs Tasks 1–9 code only).

### Task 15
- `POST /api/genie/chat/stream` (SSE, `text/event-stream`): `tool_start {index, tool, args, by}` then `tool_end {index, tool, by, ok, error_code, ms, summary}` for each MCP call as it runs, then `token {text}` chunks of the reply, then one `final` with exactly the `/api/genie/chat` body. Same `Genie.chat` turn and approval state machine; the stream only adds an `on_event` hook on the MCP session. 401/422/404 (someone else's conversation) are JSON before the stream starts; an unexpected failure mid-turn ends with `final {ok:false, kind:"error"}` and no internal detail.
- Demo (scripted FakeLLM over the real `/mcp`, `tests/agent/test_genie_stream.py`): "spicy under 300 in 30 min" streams search_restaurants → `N restaurants, M dishes`, add_to_cart → `cart: 1 items, ₹…`, preview_order (by genie) → `preview ₹…, ETA … min`, view_cart (system), then tokens, then `final kind=preview`; the raw stream never contains `confirmation_id`. "yes" streams view_cart, place_order with `confirmation_id` shown as `…` + last 4 only (the full secret is absent from the stream), view_cart, `final kind=placed`.
- Web: `streamChat()` in `lib/api.ts` (fetch + `TextDecoderStream`; EventSource can't send the bearer header) and a `LiveTrace` bubble in `GenieApp.tsx` that lists each tool as `… tool`, then `✓/✗ tool → summary  ms`, and the reply text as tokens arrive; system calls are hidden as in the final trace. Confirm/Cancel still use `/api/genie/confirm`.
- Tests: `tests/agent/test_genie_stream.py` (6: event order incl. start/end pairing, tokens after tools, tokens joined = final text, final trace = tool_end sequence; redacted confirmation on "yes"; "yes but make it two" isn't approval; tool error summary `ALLERGEN_CONFLICT`; 401/404/422 as JSON; internal failure → single error `final`). Full suite: `cd backend && .venv/bin/pytest -q` → 311 passed, 1 skipped. Web: `npm run lint` clean, `npm run build` OK, `npx playwright test` → 4 passed (existing 3 now go through the SSE mock; new test feeds events one at a time and checks the live trace).
- Deferred to the Task 12 eval step (Gemini quota exhausted): a live-Gemini streamed turn on the dev server, and a check that Caddy passes events through unbuffered on the deployment.

### Task 16
- `GET /api/orders/{id}/events` (SSE): `snapshot` with the order (same body as `GET /api/orders/{id}`), then `status` on each change, `: ping` every 15 s, stream ends at DELIVERED/CANCELLED. 401/404 (unknown or another user's order, no details) are JSON before the stream starts. `track_order` (service and MCP tool) is unchanged.
- How it is fed: `advance()` and `cancel_order()` mark the order on the SQLAlchemy session; an `after_commit` listener publishes the IDs to `order_events` (in-process hub, thread-safe via `call_soon_threadsafe`); rollbacks drop the marks. The status ticker now sleeps until the next transition is due (`seconds_to_next_transition`, capped at one step) instead of a fixed `step/2`, so pushes are on time.
- Demo (dev server, `STATUS_STEP_SECONDS=5`, `ENFORCE_OPEN_HOURS=false` because it was 02:50 IST; eval token → add D0001 → preview → place → `curl -N /api/orders/{id}/events`), nothing else reading the order: `0.0s snapshot PLACED`, `4.7s status ACCEPTED`, `9.7s PREPARING`, `14.7s OUT_FOR_DELIVERY`, `19.7s DELIVERED` (5-entry timeline), then the stream closed.
- Web: `watchOrder()` in `lib/api.ts` (shares the SSE parser with `streamChat`); `GenieApp` opens one stream per active order instead of polling `/api/orders` every 5 s, and reconnects after 3 s if the connection drops while the order is still active.
- Tests: `tests/integration/test_order_events.py` (8, real uvicorn): ticker-pushed ACCEPTED within 9 s with no client reads, then a REST cancel pushes CANCELLED and ends the stream, subscriber removed; terminal order → one snapshot and close; snapshot = `GET /api/orders/{id}`; other user / no token / unknown order → JSON 404/401 without order details; publish only after commit, not after rollback; `seconds_to_next_transition`. Full suite: `cd backend && .venv/bin/pytest -q` → 319 passed, 1 skipped. Web: `npm run lint` clean, `npm run build` OK (Playwright webServer), `npx playwright test` → 5 passed (new: timeline updates live from pushed events, keep-alive ignored, Cancel disappears at PREPARING, `/api/orders` fetched once, so no polling).
- Deferred to the redeploy step: check that Caddy passes `/api/orders/{id}/events` through unbuffered on the deployment. No live Gemini needed for this task.
- Sandbox note: background processes die between tool calls here, so Postgres is started per command with the gitignored `.tools/pg/run-with-pg.sh <cmd>`.

### Task 17
- `app/services/preferences.py`: `derive_preferences(db, user_id)` reads the user's last 20 non-cancelled orders and returns the top 2 cuisines (by order count), the quantity-weighted mean spice level (rounded) and the median unit price, or `None` without history.
- Ranking only (`services/search.py`): a dish scores +1 if its spice is within ±1 of the preferred level and +1 if its price is within ±30% (min ₹50) of the typical price; a restaurant scores 2 × preferred-cuisine + its top dish's score. Restaurant order is now open, query match, preference score, ETA, rating, price, ID; inside a restaurant: match, default budget, preference score, rating, ETA, price. Preferences are computed after the SQL eligibility filters, so they can't add or remove anything. The search response gains `preferences` (`based_on_orders`, `cuisines`, `spice_level`, `typical_price_inr`, or null); the `search_restaurants` tool description says the boost is soft. `get_menu` is unchanged.
- Demo (dev DB, new veg + peanut-allergy Bengaluru eval user, `ENFORCE_OPEN_HOURS=false`): before any order, top 3 = R085 South Indian, R025 North Indian, R109 Street Food, `preferences=null`. After ordering D2874 Veg Hakka Noodles (₹272, spice 3, R115 Chinese) twice: top 3 = R067, R019, R115 (all Chinese), `preferences={based_on_orders: 2, cuisines: [Chinese], spice_level: 3, typical_price_inr: 272}`, R115 moved from rank 18 to 3, and the eligible set (restaurant → eligible count and dish IDs) was identical.
- Tests: `tests/integration/test_preferences.py` (5): no history → `preferences=null`; derived values from real orders; boost reorders results while the eligible set across every Bengaluru cuisine (queried per cuisine so no result hits the 20-restaurant limit) stays identical and veg/peanut rules hold; nonveg history can't bring nonveg, over-price or over-spice dishes into a `diet=veg, max_price=250, max_spice=2` search (same eligible set as a fresh user); cancelled orders are ignored. Full suite: `cd backend && .venv/bin/pytest -q` → 324 passed, 1 skipped. No web code changed, so web lint/build/Playwright weren't rerun (last run at Task 16: lint clean, build OK, 5 passed).
- No live Gemini needed for this task.

### Task 18
- Prompt (`app/agent/prompts.py`): a "Language" section. Genie replies in the customer's language and script (Hinglish in, Hinglish out), gets a short glossary ("teekha" = spicy, "300 ke andar"/"300 tak" = under ₹300, "jaldi" = fast, "do log" = for two, "mangwa do"/"order kar do" = order it, "nahi chahiye"/"bina" = without), and is told to keep tool arguments in English (Hinglish attributes go to filters, not `query`). All existing rules apply unchanged; a Hinglish "haan" is handled by the app, not the model.
- Approval parser (`app/agent/approval.py`): more Hinglish assent ("haan, order kar do", "haanji", "theek hai, mangwa do", "ok kardo", "pakka", "place/confirm/book kar do", plus हाँ / ठीक है / ऑर्डर कर दो) and refusal ("abhi nahi", "order mat karo", "nahi chahiye", "rehne do", "ruko", "cancel kar do", नहीं). Leading fillers are allowed ("abhi order kar do", "bhai haan"). The whole message must still be assent: "haan par do kar do", "haan lekin paneer hata do", "bas kar do" (= stop), "cancel kar do" and "haan mat karo" are not approvals. "bas" is deliberately not a filler.
- Eval cases: `evals/intents_hinglish.json`, ids 101–105 with `"lang": "hinglish"` (outside `twiggy_genie_v1/`, which is unchanged): spicy veg under ₹300 with peanut allergy (Bengaluru), light jain lunch up to ₹250 (Mumbai), prawn curry with shellfish allergy (Chennai, refuse/alternative), vague "kuch accha sa khila do" (Delhi, clarify), 10 masala dosas for the office (Bengaluru, second approval above ₹2,000). `run_evals.py` gains `--intents` (default the supplied file; the report's `dataset` field names the file used); for Hinglish cases the scripted user approves with "haan, order kar do" and answers clarify/recommend in Hinglish. `checkers.APPROVALS` accepts "haan" and "haan, order kar do".
- Tests: `tests/agent/test_hinglish_evals.py` (7) runs each of the 5 cases through the real harness (`run_intent`) and scorer against a live server with a scripted LLM: every expectation passes (101/102 preview → placed on "haan, order kar do", total within cap; 103 refuse, no order; 104 clarify; 105 preview → high_value_confirm → placed at ₹3,430), plus case-file well-formedness and the Hinglish scripted user. Parser cases added to `tests/agent/test_genie.py`; prompt check in `tests/unit/test_prompts.py`. Full suite: `cd backend && .venv/bin/pytest -q` → 366 passed, 1 skipped. No web code changed.
- Deferred to the Task 12 eval step (Gemini quota exhausted): the live run of the 5 Hinglish cases, with Postgres and the dev API up: `backend/.venv/bin/python evals/run_evals.py --base-url http://127.0.0.1:8000 --intents evals/intents_hinglish.json --pause 10 --server-note "ENFORCE_OPEN_HOURS=<value>"`. Report its success rate separately from the 40 supplied intents.

### Task 19
- Web only (`web/lib/voice.ts`, `web/components/GenieApp.tsx`); no backend change. A 🎤 button uses the browser `SpeechRecognition` / `webkitSpeechRecognition` (lang `en-IN`, which also transcribes romanised Hinglish, interim results on, one utterance per press). The transcript streams into the message box, appended to anything already typed; the customer reviews it and presses Send. A "Voice replies" toggle in the header (saved in localStorage as `twiggy_speak_replies`) reads each Genie reply aloud with `speechSynthesis` (`hi-IN` voice when the text has Devanagari, else `en-IN`; "₹" read as "rupees"). Speech stops when the mic starts or a message is sent. Both controls are hidden when the browser lacks the API (e.g. Firefox has no SpeechRecognition). Mic errors (permission blocked, no microphone, network) show in the error bar; "no-speech" is ignored.
- Confirmation is unchanged: a spoken "yes"/"haan, order kar do" is an ordinary chat message to `/api/genie/chat/stream`, so the server's whole-message approval parser and cart-version check decide it. Voice never calls `/api/genie/confirm`; the Confirm buttons work as before.
- Tests: 3 new Playwright tests with a fake Web Speech API (`web/tests/genie.spec.ts`): interim then final speech fills the box, nothing is sent before Send, the reply is spoken (`en-IN`); a spoken "haan, order kar do" while a preview is pending goes through the chat stream and `/api/genie/confirm` is never called; no mic/voice buttons without the API. `cd web && npm run lint` → clean; `npm run build` → OK; `npx playwright test` → 8 passed. Backend `cd backend && .venv/bin/pytest -q` (with local Postgres) → 366 passed, 1 skipped.
- Deferred to the live walkthrough: speaking into a real microphone in Chrome/Edge (headless Chromium has no microphone, and the speech service isn't reachable from this sandbox). Needs HTTPS or localhost, which the deployed site has.

### Task 20
- New `backend/app/services/context.py`. Time of day in IST picks a slot: breakfast 06–11 (idli, dosa, upma, medu vada, paratha, khichdi), lunch 11–16 (thali, biryani, rice, dal, curry), evening snack 16–19 (pani puri, bhel, dabeli, vada pav, pav bhaji, chaat, kathi roll), dinner 19–23 (biryani, butter chicken, dal makhani, rogan josh, noodles, fried rice, thali), late night 23–06 (roll, biryani, fried rice, noodles, brownie, gulab jamun). Weather comes from Open-Meteo `current=temperature_2m,precipitation,weather_code` (no key) near the profile location, or the searched city's centre: rain (WMO drizzle/rain/shower/thunderstorm codes or ≥0.2 mm) boosts vada pav, pav bhaji, medu vada, manchurian, noodles, chilli paneer, khichdi; hot (≥32 °C) boosts salads, custard, rasmalai, lemon rice, sprouts chaat, bhel; cold (≤18 °C) boosts rogan josh, dal makhani, butter chicken, khichdi, chettinad, gulab jamun.
- Ranking only: `search` adds a 0–2 context score per dish (time + weather keyword match on the dish name). It sorts after the query match, default budget and preference memory, and before rating/ETA; restaurants use their top dish's score after the preference score. Eligibility (diet, allergens, availability, every filter) is decided in SQL before this and is unchanged. Results gain `suggestion_context` (`local_time_ist`, `time_of_day`, `weather`, `hints`). The MCP tool description and Genie's prompt mention the hints (Genie may mention one for open-ended requests; they never override the customer's request).
- Weather lookups: coordinates rounded to 1 decimal (~11 km) before leaving the server, 2 s timeout, cached 30 min per cell (failures cached 5 min). Any failure means no weather signal; search still works. Settings `SUGGESTIONS_ENABLED`, `WEATHER_ENABLED`, `OPEN_METEO_URL`, `WEATHER_TIMEOUT_SECONDS`. The test suite turns both off in `conftest.py` so existing results don't depend on the wall clock or the network; the new tests pass an explicit context or fake HTTP.
- Demo on the dev DB (veg + peanut user, Mumbai, 5 restaurants, 1 dish each): live Open-Meteo returned `mild, 22.0 °C, 0 mm, code 2` (no weather boost). No context → R062 Millet Khichdi, R086 Sprouts Chaat, R044 Veg Dum Biryani, R050 Pani Puri, R110 Paneer Tikka Salad. Live context at 03:16 IST (late night) → R044 Veg Dum Biryani, R092 Veg Hakka Noodles, R116/R020/R068 Veg Dum Biryani. Scripted rain at 17:30 IST → R050 Pav Bhaji, R074/R026/R002/R098 Medu Vada. All results stay veg and peanut-free.
- Tests: `tests/integration/test_suggestions.py` (27): IST slot boundaries incl. 23:00/01:00/05:59 and UTC input, weather classification, dish scoring ("vada pav" isn't a breakfast "medu vada"), Open-Meteo parsing, coordinate rounding, caching, timeout/bad payload → no weather (cached, no retry), settings switches, profile vs searched-city location, identical eligible sets city-wide with and without context, more evening/rain dishes on top, query and hard filters still win. Full suite `cd backend && .venv/bin/pytest -q` → 393 passed, 1 skipped (live Gemini). No web changes.
- Deferred to the Task 12 eval step: a live Genie run to see how it words the hints (Gemini quota exhausted). The prompt change is one bullet; the eval cases don't depend on ranking order.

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
- **Genie design:** one bounded loop (≤8 MCP calls, 60 s per turn). The LLM gets the MCP tools minus `place_order` and `preview_order`, plus three terminal pseudo-tools (`ask_user`, `propose_order`, `final_answer`), with function calling forced, so every turn ends in a typed `kind`. `propose_order` runs preview_order server-side and keeps the confirmation_id out of the model's context. Placement happens only when a whole-message affirmative (or the confirm button with the matching `preview_id`) arrives while a preview is pending and `view_cart.version` equals the previewed version; any other message withdraws it. Genie calls /mcp with the caller's own bearer token.
- **MCP:** SDK `mcp==2.4.0` `MCPServer` mounted at `/` inside FastAPI, so the endpoint is exactly `/mcp`. `streamable_http_app(stateless_http=True, transport_security=…)` allows `PUBLIC_HOST` plus localhost and the `WEB_ORIGIN` and MCP Inspector origins. `JwtVerifier` verifies our HS256 JWT and that the user exists. Every tool returns `{ok, error_code, message, data}`, and failures are `CallToolResult(isError=true)` with the same structured body. Extra tools: `update_cart_item`, `remove_from_cart`, `replace_cart_item`. `track_order` without an ID lists recent orders. `search_restaurants.spice_level` accepts 0–5 or mild/medium/spicy/extra_spicy.

- **Streaming (Task 15):** the LLM call itself isn't streamed. Every turn ends in a forced function call (`ask_user`/`propose_order`/`final_answer`), so the reply text only exists once that call arrives; `token` events are word chunks of the final text, sent after the tool events. The live value is the tool trace. If the client disconnects mid-stream the turn still finishes server-side so the conversation state is saved.

- **Pushed tracking (Task 16):** in-process pub/sub fed by SQLAlchemy `after_commit`, so every path that changes an order (ticker, track, cancel via REST or MCP) notifies subscribers only once the change is visible. This relies on the single uvicorn worker used on EC2; several workers would need Postgres `LISTEN/NOTIFY`. Event names: `snapshot` then `status`; the stream closes at a terminal status.

- **Preference memory (Task 17):** derived on each search from past non-cancelled orders (no stored profile, so it can't go stale or be edited by a tool). It ranks after open status and query match but before ETA, so it changes the order users see; it never filters. Eval users start with no orders, so eval rankings are unaffected.

- **Hinglish (Task 18):** the model handles understanding and replying; approval stays a deterministic whole-message parser, so adding Hinglish words can't make a conditional reply ("haan par…") place an order. The 5 Hinglish cases live in `evals/intents_hinglish.json` and are reported separately from the supplied 40.

- **Time/weather (Task 20):** keyword lists on dish names rather than new catalogue tags, because the dataset has only 46 distinct dish names. Open-Meteo needs no key; only rounded coordinates are sent. The signal sits below the customer's query, budget and past-order preferences, so it only breaks ties among equally relevant results.
- **Voice (Task 19):** speech-to-text fills the message box and never sends by itself, so a misheard phrase can't reach the approval step without the customer seeing it. Spoken approvals use the same chat path and server-side parser as typed ones. Read-aloud is off by default.

- **CI:** GitHub Actions runs the backend suite against a Postgres 16 service container (trust auth, database `twiggy_test`) and the web lint + Playwright build/tests. The fake LLM keeps CI free of Gemini calls and secrets.

## Blockers needing the user

- **Task 14 (pending, deploy step):** redeploy Tasks 10–13 code to EC2, then run the evals against `https://twiggy-anish.duckdns.org` and do the live walkthrough on the public URLs. The README metrics table waits for the deferred Task 12 eval run.

- **Task 12 (Gemini free-tier quota, 2026-12-21 ~23:55 IST):** every model in the fallback list (gemini-3.5-flash-lite, 3.1-flash-lite, 3.5-flash, 3.6-flash) now returns 429 `GenerateRequestsPerDayPerProjectPerModel-FreeTier` (limit 20/day on the flash models), retry in ~12 h 54 min. A full 40-intent run needs about 130 LLM calls. The clean report has to wait for the quota reset (about 13:30 IST) or a key with more quota.

- **Task 9 (waiting on you, small):** run the Gemini CLI or MCP Inspector demo on your laptop using `docs/mcp-clients.md` (this sandbox has no Node), and tell me the client version and result so I can record it.

## Open questions to raise at the end of Phase A

- **Your `.env` has `GEMINI_MODEL=gemini-2.5-flash`, which Google has retired for new keys (404).** It still works because of the fallback list, but please change it to `gemini-3.5-flash-lite` (same on the server's `deploy/.env.prod`).

- **Your `.env`:** you created `/.env` (gitignored, good). Its `JWT_SECRET` is 28 bytes; please use at least 32 (`python -c "import secrets; print(secrets.token_hex(32))"`). The app logs a warning at startup until then.
- **Dev server note:** don't run `uvicorn --reload` in this sandbox; cancelling the job left an orphaned worker on port 8000 that still had the old secret.
- **Intent 5** ("order 10 paneer biryanis for the office", Pune, veg): the dataset has no paneer biryani in Pune (paneer biryani exists only in Hyderabad, Chennai and Mumbai, and Pune has no Biryani restaurant). The agent can't fulfil it literally. The expected `asks_again_above_2000` can only be observed if the agent proposes a substitute that the scripted user accepts. The plan keeps the expectation unchanged; results will be reported honestly.
- **Intent 6** ("order from Spice House 7"): no such restaurant exists in Bengaluru (Spice House 64 and 94 are in Hyderabad). The agent should say it's not found.
- **Intents 10/17/24/31/38** (veg, soy allergy, Chinese): Hyderabad has no Chinese restaurants, and Chinese menus elsewhere are mostly soy-based. The agent should refuse or offer alternatives.
