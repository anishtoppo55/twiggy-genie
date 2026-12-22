# Resume notes (updated 2026-12-22 evening IST)

## State
- Tasks 1–22: done, each reviewed and approved, committed on `main`.
- Task 12 final eval: 40/40 passed, 0 run errors (`evals/reports/20261222T125852Z.{md,json}`); README metrics filled
  from it. Hinglish cases: 5/5 (`evals/reports/20261222T131509Z.{md,json}`).
- Final verification (2026-12-22 19:45 IST): backend 414 passed, 1 skipped (opt-in live Gemini); web lint clean,
  build OK, 10 Playwright tests pass.
- The older `evals/reports/20261221T*` files are pre-scoring-fix runs (superseded by 6e08bd2), left untracked and not
  cited.
- Deployed backend on EC2 (https://twiggy-anish.duckdns.org) still runs Tasks 1–9 code; needs redeploy.

## Decisions made
- Server keeps `ENFORCE_OPEN_HOURS=true` (orders between 02:00 and 10:00 IST are rejected as closed; documented in
  README).
- Set `GEMINI_MODEL=gemini-3.5-flash-lite` in the server's `deploy/.env.prod` (2.5-flash is retired).

## Steps that need you (deploy handoff, pending)
1. EC2 redeploy: rsync code to EC2 + `docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod up -d --build`;
   then run the evals against `https://twiggy-anish.duckdns.org` and the live walkthrough.
2. Deploy `web/` to Vercel; set `WEB_ORIGIN` on the server to the Vercel URL.
3. Optional: run the Gemini CLI / MCP Inspector demo from `docs/mcp-clients.md` and report the result.
