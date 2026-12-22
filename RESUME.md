# Resume notes (session paused 2026-12-22, early morning IST)

## State
- Tasks 1–11 and 13–22: done, each reviewed and approved, committed on `main` (latest feature commit 22f8669, Task 22).
- Task 12 (final eval run): NOT done. Blocked by the Gemini free-tier daily quota (HTTP 429 on all models; resets ~13:30 IST on 2026-12-22).
  - Eval code fixes are committed (6e08bd2). Earlier reports in `evals/reports/` are NOT final (scoring changed).
  - README metrics table is a placeholder until this run.
- Backend tests: 414 passed, 1 skipped (opt-in live Gemini). Web: lint/build clean, 10 Playwright tests pass.
- Deployed backend on EC2 (https://twiggy-anish.duckdns.org) still runs Tasks 1–9 code; needs redeploy.

## Decisions made
- Eval: wait for the quota reset (no new key); run after 13:30 IST, during open hours.
- Server keeps `ENFORCE_OPEN_HOURS=true` (orders between 02:00 and 10:00 IST are rejected as closed; document this in README).
- Change `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env` and on the server's `deploy/.env.prod` (2.5-flash is retired).

## Workflow
- Workflow `wf_a7b20d238e3a5caa` ("twiggy-genie-complete-remaining-tasks") is paused at step `code-t12-final`.
  Remaining steps: code-t12-final → review-t12-final → final-verify → deploy-handoff.
- If the workflow can't be resumed in a new session, start a new one with this brief: run the deferred Task 12 eval
  (check quota first; run `evals/run_evals.py --limit 40` plus `--intents evals/intents_hinglish.json`, against local
  Postgres on 5433 and uvicorn on 8000 as long-lived background jobs, no --reload), fix real failures with regression
  tests, commit the report, mark Task 12 done, fill README metrics; then full verification; then write the EC2 redeploy
  and Vercel deploy steps into deploy/README.md for the user to run.

## Steps that need you
1. After ~13:30 IST: say "resume" (or start the brief above).
2. Deploy handoff: rsync code to EC2 + `docker compose ... up -d --build`; deploy `web/` to Vercel; set `WEB_ORIGIN`.
3. Optional: run the Gemini CLI / MCP Inspector demo from `docs/mcp-clients.md` and report the result.
