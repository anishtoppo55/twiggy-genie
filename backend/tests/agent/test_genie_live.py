"""Real Gemini smoke test (uses free-tier quota). Run with: RUN_LIVE_LLM=1 pytest tests/agent/test_genie_live.py"""

import os
from pathlib import Path

import pytest

from app.agent.llm import GeminiLLM
from app.agent.loop import Genie
from app.auth import decode_access_token
from tests.mcp_helpers import eval_token


def _key() -> str | None:
    env = Path(__file__).resolve().parents[3] / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("GEMINI_API_KEY="):
                return line.split("=", 1)[1].strip() or None
    return None


pytestmark = pytest.mark.skipif(os.environ.get("RUN_LIVE_LLM") != "1" or not _key(),
                                reason="set RUN_LIVE_LLM=1 and GEMINI_API_KEY in .env")


async def test_intent_1_live(live_server):
    from app.config import Settings

    s = Settings()
    models = [s.gemini_model] + s.gemini_fallback_models.split(",")
    g = Genie(GeminiLLM(_key(), models), f"{live_server}/mcp", turn_timeout=90)
    token = eval_token(live_server, diet="veg", allergens=["peanut"], city="Bengaluru")
    uid = decode_access_token(token)["sub"]
    r = await g.chat(uid, token, "order something spicy under 300 that arrives in 30 minutes, no peanuts, "
                                 "I am vegetarian")
    assert r.kind in {"preview", "clarify"}, r.text
    if r.kind == "preview":
        assert r.preview["total_inr"] <= 300
        assert all("peanut" not in i["allergens"] and i["veg_type"] == "veg" for i in r.preview["items"])
