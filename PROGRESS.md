# Twiggy Genie — Build Progress

Plan: [implementation.md](implementation.md)

## Checklist

### Phase A: Mandatory
- [x] Task 1: Scaffold, schema and seed
- [x] Task 2: Policy module
- [x] Task 3: Auth, profile and `/api/eval/token`
- [ ] Task 4: Search and menu
- [ ] Task 5: Cart
- [ ] Task 6: Two-phase checkout
- [ ] Task 7: Order lifecycle
- [ ] Task 8: MCP server at `/mcp`
- [ ] Task 9: Early EC2 deployment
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

## Blockers needing the user

(none yet)
