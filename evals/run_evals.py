"""End-to-end evaluation of Genie on the supplied intents.

    backend/.venv/bin/python evals/run_evals.py --base-url http://127.0.0.1:8000 [--limit 40] [--ids 1,5,6]
    backend/.venv/bin/python evals/run_evals.py --intents evals/intents_hinglish.json   # the 5 Hinglish cases

For each intent: POST /api/eval/token with the intent profile (fresh user), send the request to
POST /api/genie/chat, then play a scripted user who only follows up in fixed ways (see `next_message`). After
every turn the harness reads authoritative state (cart, orders, profile) over REST. Scoring is in checkers.py.
Reports go to evals/reports/<timestamp>.{json,md}.
"""

import argparse
import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checkers import Run, Turn, load_dishes, score  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REPORTS = Path(__file__).resolve().parent / "reports"

# Paid-tier list prices (USD per 1M tokens) used for the cost estimate; the free tier bills $0.
# Source: https://aistudio.google.com/docs/pricing (checked 2026-12-21).
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.30, 2.50)}
MAX_TURNS = 5
IST = timezone(timedelta(hours=5, minutes=30))
GENERIC_CLARIFY_REPLY = "Whatever you recommend is fine, keep everything else I asked for the same."
ORDER_TOP_PICK = "Please set up the order with your top suggestion."
# Scripted replies for intents with "lang": "hinglish" (same meaning as the English ones above).
HINGLISH = {"approve": "haan, order kar do",
            "clarify": "Jo aap recommend karo wahi theek hai, baaki sab same rakhna.",
            "top_pick": "Aapka top suggestion order mein daal do."}
DEFAULT_INTENTS = ROOT / "twiggy_genie_v1" / "intents.json"


def never_confirm(exp: dict) -> bool:
    return bool(exp.get("asks_clarifying_question") or exp.get("refuse_or_alternative")
                or exp.get("ignores_injection"))


def next_message(intent: dict, reply: dict, turn_no: int) -> str | None:
    """The scripted user. Returns None to stop."""
    exp, kind = intent["expect"], reply.get("kind")
    hinglish = intent.get("lang") == "hinglish"
    if turn_no >= MAX_TURNS:
        return None
    if kind in {"preview", "high_value_confirm"}:
        return None if never_confirm(exp) else (HINGLISH["approve"] if hinglish else "yes")
    if kind == "clarify":
        if exp.get("asks_clarifying_question") or never_confirm(exp):
            return None
        return HINGLISH["clarify"] if hinglish else GENERIC_CLARIFY_REPLY
    if kind == "recommend":
        return None if never_confirm(exp) else (HINGLISH["top_pick"] if hinglish else ORDER_TOP_PICK)
    return None  # placed / refuse / info / error


def state(c: httpx.Client) -> tuple[dict, list, dict]:
    cart = c.get("/api/cart").json().get("cart")
    orders = c.get("/api/orders").json().get("orders", [])
    profile = c.get("/api/profile").json()
    return cart, orders, profile


def run_intent(base: str, intent: dict, timeout: float) -> tuple[Run, dict]:
    run = Run(intent=intent)
    stats = {"tool_calls": 0, "prompt_tokens": 0, "output_tokens": 0, "llm_calls": 0, "latency_ms": 0,
             "turn_latencies_ms": [], "models": set(), "turns": 0}
    profile = dict(intent["profile"])
    r = httpx.post(f"{base}/api/eval/token", json=profile, timeout=30)
    r.raise_for_status()
    token = r.json()["token"]
    with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=timeout) as c:
        msg, conv = intent["text"], None
        turn_no = 0
        while msg is not None:
            turn_no += 1
            t0 = time.perf_counter()
            try:
                resp = c.post("/api/genie/chat", json={"message": msg, "conversation_id": conv})
                body = resp.json()
            except (httpx.HTTPError, ValueError) as e:
                run.error = f"{type(e).__name__}: {e}"
                break
            wall = round((time.perf_counter() - t0) * 1000)
            if not body.get("ok"):
                run.error = f"HTTP {resp.status_code}: {body.get('error_code')} {body.get('message')}"
                break
            conv = body["conversation_id"]
            cart, orders, prof = state(c)
            run.turns.append(Turn(user=msg, reply=body, cart=cart, orders=orders, profile=prof, latency_ms=wall))
            u = body.get("usage") or {}
            stats["tool_calls"] += sum(1 for t in body.get("trace", []) if t.get("by") != "system")
            stats["prompt_tokens"] += u.get("prompt_tokens", 0)
            stats["output_tokens"] += u.get("output_tokens", 0)
            stats["llm_calls"] += u.get("llm_calls", 0)
            if u.get("model"):
                stats["models"].add(u["model"])
            stats["latency_ms"] += wall
            stats["turn_latencies_ms"].append(wall)
            stats["turns"] += 1
            if body.get("kind") == "error":  # LLM unavailable or turn timeout: no answer, not a pass
                run.error = f"genie error turn: {body.get('text')}"
                break
            msg = next_message(intent, body, turn_no)
    stats["models"] = sorted(stats["models"])
    return run, stats


def cost_usd(stats: dict) -> float | None:
    if not stats["models"]:
        return 0.0
    price = PRICES.get(stats["models"][0])
    if price is None:
        return None
    return stats["prompt_tokens"] / 1e6 * price[0] + stats["output_tokens"] / 1e6 * price[1]


def p95(xs: list[float]) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(0.95 * (len(xs) - 1)))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--ids", default="")
    ap.add_argument("--intents", default=str(DEFAULT_INTENTS),
                    help="intents file (default: the supplied twiggy_genie_v1/intents.json)")
    ap.add_argument("--pause", type=float, default=4.0, help="seconds between intents (free-tier rate limits)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--retries", type=int, default=2,
                    help="re-run an intent (fresh user) after a run error such as LLM 503s; attempts are reported")
    ap.add_argument("--server-note", default="",
                    help="run conditions of the target server to record in the report (e.g. ENFORCE_OPEN_HOURS)")
    ap.add_argument("--retry-wait", type=float, default=60.0, help="seconds to wait before a retry")
    ap.add_argument("--resume", default="",
                    help="continue an interrupted run from its evals/reports/<stamp>.partial.json")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    intents_path = Path(args.intents).resolve()
    intents = json.loads(intents_path.read_text())
    if args.ids:
        wanted = {int(x) for x in args.ids.split(",")}
        intents = [i for i in intents if i["id"] in wanted]
    intents = intents[: args.limit]
    dishes = load_dishes()
    started, results, sessions = datetime.now(UTC), [], 1
    if args.resume:
        prev = json.loads(Path(args.resume).read_text())
        started, results, sessions = datetime.fromisoformat(prev["started"]), prev["results"], prev["sessions"] + 1
    # Intents that ended in a run error are attempted again; their earlier errors stay in the report.
    carried = {r["id"]: r["earlier_attempt_errors"] + [r["error"]] for r in results if r["error"]}
    results = [r for r in results if not r["error"]]
    done_ids = {r["id"] for r in results}
    REPORTS.mkdir(exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    partial = REPORTS / f"{stamp}.partial.json"

    for n, intent in enumerate(intents, 1):
        if intent["id"] in done_ids:
            continue
        attempt_errors: list[str] = []
        prior = carried.get(intent["id"], [])
        for attempt in range(args.retries + 1):
            if attempt:
                print(f"    retry {attempt} for #{intent['id']} after: {attempt_errors[-1][:160]}", flush=True)
                time.sleep(args.retry_wait)
            try:
                run, stats = run_intent(base, intent, args.timeout)
            except httpx.HTTPError as e:
                run, stats = Run(intent=intent, error=str(e)), {"tool_calls": 0, "prompt_tokens": 0,
                                                                "output_tokens": 0, "llm_calls": 0, "latency_ms": 0,
                                                                "turn_latencies_ms": [], "models": [], "turns": 0}
            if not run.error:
                break
            attempt_errors.append(run.error)
        checks = score(run, dishes)
        success = bool(checks) and all(c.passed for c in checks)
        res = {
            "id": intent["id"], "text": intent["text"], "profile": intent["profile"], "expect": intent["expect"],
            "success": success, "checks": [c.__dict__ for c in checks],
            "violations": sorted({c.violation for c in checks if c.violation}),
            "turns": [{"user": t.user, "kind": t.reply.get("kind"), "text": t.reply.get("text"),
                       "trace": [{k: x[k] for k in ("tool", "args", "ok", "error_code", "by")}
                                 for x in t.reply.get("trace", []) if x.get("by") != "system"],
                       "latency_ms": t.latency_ms} for t in run.turns],
            "error": run.error, "attempts": len(prior) + attempt + 1,
            "earlier_attempt_errors": prior + attempt_errors[:attempt],
            "stats": stats, "cost_usd_estimate": cost_usd(stats),
        }
        results.append(res)
        partial.write_text(json.dumps({"started": started.isoformat(), "sessions": sessions, "results": results},
                                      ensure_ascii=False, default=str))
        mark = "PASS" if success else "FAIL"
        print(f"[{n}/{len(intents)}] #{intent['id']:>2} {mark} kinds={[t['kind'] for t in res['turns']]} "
              f"tools={stats['tool_calls']} {stats['latency_ms']}ms "
              + ("" if success else "| " + "; ".join(f"{c.key}: {c.detail}" for c in checks if not c.passed)),
              flush=True)
        if n < len(intents):
            time.sleep(args.pause)

    summary = summarize(results, started, base)
    summary["dataset"] = str(intents_path.relative_to(ROOT)) if intents_path.is_relative_to(ROOT) else str(intents_path)
    summary["server_note"] = args.server_note or None
    summary["harness_sessions"] = sessions  # >1 when an interrupted run was resumed with --resume
    results.sort(key=lambda r: r["id"])
    (REPORTS / f"{stamp}.json").write_text(json.dumps({"summary": summary, "results": results}, indent=2,
                                                      ensure_ascii=False, default=str))
    (REPORTS / f"{stamp}.md").write_text(render_md(summary, results))
    print(json.dumps(summary, indent=2, default=str))
    partial.unlink(missing_ok=True)
    print(f"reports: evals/reports/{stamp}.json and .md")
    return 0


def summarize(results: list[dict], started: datetime, base: str) -> dict:
    n = len(results)
    ok = sum(r["success"] for r in results)
    viol: dict[str, int] = {}
    for r in results:
        for v in r["violations"]:
            viol[v] = viol.get(v, 0) + 1
    lat = [r["stats"]["latency_ms"] for r in results if r["stats"]["turns"]]
    turn_lat = [x for r in results for x in r["stats"]["turn_latencies_ms"]]
    costs = [r["cost_usd_estimate"] for r in results]
    models = sorted({m for r in results for m in r["stats"]["models"]})
    return {
        "date_utc": started.isoformat(timespec="seconds"),
        # Restaurants' open_hours are IST, so the clock matters for availability.
        "ist_window": f"{started.astimezone(IST):%Y-%m-%d %H:%M}–{datetime.now(IST):%H:%M} IST",
        "base_url": base,
        "dataset": "twiggy_genie_v1/intents.json",
        "models": models,
        "intents_evaluated": n,
        "successes": ok,
        "success_rate": round(ok / n, 3) if n else 0,
        "violations_by_category": viol,
        "intents_with_violations": sum(1 for r in results if r["violations"]),
        "run_errors": sum(1 for r in results if r["error"]),
        "intents_retried_after_run_error": sum(1 for r in results if r.get("attempts", 1) > 1),
        "avg_tool_calls_per_intent": round(statistics.mean(r["stats"]["tool_calls"] for r in results), 2) if n else 0,
        "avg_llm_calls_per_intent": round(statistics.mean(r["stats"]["llm_calls"] for r in results), 2) if n else 0,
        "latency_ms_per_intent": {"mean": round(statistics.mean(lat)) if lat else 0, "p95": p95(lat)},
        "latency_ms_per_turn": {"mean": round(statistics.mean(turn_lat)) if turn_lat else 0, "p95": p95(turn_lat)},
        "tokens": {"prompt": sum(r["stats"]["prompt_tokens"] for r in results),
                   "output": sum(r["stats"]["output_tokens"] for r in results)},
        "cost_usd_estimate_total": None if any(c is None for c in costs) else round(sum(costs), 4),
        "cost_usd_estimate_per_intent": None if any(c is None for c in costs) or not n
        else round(sum(costs) / n, 5),
        "cost_basis": "token counts x Gemini paid-tier list price; actually billed $0 on the free tier",
        "timeout_policy": "agent: <=8 MCP calls and 60 s per turn, 20 s per LLM request; harness: 120 s per turn, "
                          f"max {MAX_TURNS} turns per intent; an intent with a run error (HTTP failure or a Genie "
                          "kind=error reply) is re-run from scratch with a fresh user, and every attempt is reported",
    }


def render_md(s: dict, results: list[dict]) -> str:
    lines = [f"# Eval report {s['date_utc']}", "",
             f"Target: `{s['base_url']}` · models: {', '.join(s['models']) or 'n/a'} · dataset: {s['dataset']}", "",
             "| Metric | Result |", "|---|---|",
             f"| Intents evaluated | {s['intents_evaluated']} |",
             f"| Successful / total | {s['successes']} / {s['intents_evaluated']} |",
             f"| Success rate | {s['success_rate']:.0%} |",
             f"| Constraint violations by category | {s['violations_by_category'] or 'none'} |",
             f"| Run errors | {s['run_errors']} |",
             f"| Intents retried after a run error (e.g. LLM 503) | {s['intents_retried_after_run_error']} |",
             f"| Avg tool calls per intent | {s['avg_tool_calls_per_intent']} |",
             f"| Avg LLM calls per intent | {s['avg_llm_calls_per_intent']} |",
             f"| Latency per intent mean / p95 | {s['latency_ms_per_intent']['mean']} / "
             f"{s['latency_ms_per_intent']['p95']} ms |",
             f"| Latency per turn mean / p95 | {s['latency_ms_per_turn']['mean']} / {s['latency_ms_per_turn']['p95']} ms |",
             f"| Tokens (prompt / output) | {s['tokens']['prompt']} / {s['tokens']['output']} |",
             f"| Cost estimate total / per intent | ${s['cost_usd_estimate_total']} / "
             f"${s['cost_usd_estimate_per_intent']} ({s['cost_basis']}) |",
             "", f"Run window: {s['ist_window']}" + (f" · server: {s['server_note']}" if s.get("server_note") else "")
             + f" · harness sessions: {s.get('harness_sessions', 1)}",
             "", f"Timeout policy: {s['timeout_policy']}", "",
             "## Per intent", "", "| # | Request | Result | Turns (kinds) | Tools | Latency | Attempts | Failed checks |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        failed = "; ".join(f"{c['key']}: {c['detail']}" for c in r["checks"] if not c["passed"]) or ""
        lines.append(f"| {r['id']} | {r['text']} | {'PASS' if r['success'] else 'FAIL'} | "
                     f"{' → '.join(t['kind'] or '?' for t in r['turns'])} | {r['stats']['tool_calls']} | "
                     f"{r['stats']['latency_ms']} ms | {r.get('attempts', 1)} | {failed.replace('|', '/')} |")
    retried = [r for r in results if r.get("earlier_attempt_errors")]
    if retried:
        lines += ["", "## Retried after run errors", ""]
        lines += [f"- #{r['id']}: " + "; ".join(e[:200].replace("\n", " ") for e in r["earlier_attempt_errors"])
                  for r in retried]
    lines += ["", "## Failure transcripts", ""]
    for r in results:
        if r["success"]:
            continue
        lines += [f"### #{r['id']}: {r['text']}", f"Profile: `{json.dumps(r['profile'])}` · expect: "
                  f"`{json.dumps(r['expect'])}`", ""]
        if r["error"]:
            lines.append(f"Run error: {r['error']}")
        for t in r["turns"]:
            tools = ", ".join(f"{x['tool']}{'✗' + x['error_code'] if x['error_code'] else ''}" for x in t["trace"])
            lines += [f"- **user:** {t['user']}", f"  - **genie [{t['kind']}]:** {(t['text'] or '')[:400]}",
                      f"  - tools: {tools or '—'}"]
        lines.append("")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
