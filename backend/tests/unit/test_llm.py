import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.agent import llm as llm_mod
from app.agent.llm import GeminiLLM, LLMUnavailable


def _err(code):
    return genai_errors.APIError(code, {"error": {"code": code, "message": f"err {code}"}})


class _Models:
    def __init__(self, script):
        self.script = script
        self.calls = []

    async def generate_content(self, model, contents, config):
        self.calls.append(model)
        outcome = self.script[model].pop(0) if self.script.get(model) else _err(503)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _ok():
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(text="hi")]))])


def make(script, models):
    g = GeminiLLM.__new__(GeminiLLM)
    fake = _Models(script)
    g._client = type("C", (), {"aio": type("A", (), {"models": fake})()})()
    g.models, g.max_retries, g.base_delay, g.temperature = models, 2, 0, 0.2
    return g, fake


@pytest.fixture(autouse=True)
def reset_dead():
    llm_mod._DEAD_MODELS.clear()
    yield
    llm_mod._DEAD_MODELS.clear()


async def test_404_model_skipped_and_remembered():
    g, fake = make({"old": [_err(404)], "new": [_ok(), _ok()]}, ["old", "new"])
    r = await g.generate(system="s", contents=[], tools=[], force_tool=False)
    assert r.text == "hi" and r.usage.model == "new"
    await g.generate(system="s", contents=[], tools=[], force_tool=False)
    assert fake.calls == ["old", "new", "new"]


async def test_503_moves_to_next_model_immediately():
    g, fake = make({"a": [_err(503)], "b": [_ok()]}, ["a", "b"])
    r = await g.generate(system="s", contents=[], tools=[], force_tool=False)
    assert r.usage.model == "b" and r.usage.retries == 1 and fake.calls == ["a", "b"]


async def test_all_unavailable_raises():
    g, _ = make({}, ["a", "b"])
    with pytest.raises(LLMUnavailable):
        await g.generate(system="s", contents=[], tools=[], force_tool=False)


async def test_non_retryable_raises():
    g, _ = make({"a": [_err(400)]}, ["a", "b"])
    with pytest.raises(LLMUnavailable):
        await g.generate(system="s", contents=[], tools=[], force_tool=False)


async def test_sdk_read_timeout_moves_to_next_model():
    # Regression: eval #22 got HTTP 500 from /api/genie/chat because google-genai raised httpx2.ReadTimeout,
    # which the adapter didn't catch.
    import httpx2

    g, fake = make({"a": [httpx2.ReadTimeout("slow")], "b": [_ok()]}, ["a", "b"])
    r = await g.generate(system="s", contents=[], tools=[], force_tool=False)
    assert r.usage.model == "b" and r.usage.retries == 1 and fake.calls == ["a", "b"]


async def test_sdk_timeouts_everywhere_become_llm_unavailable():
    import httpx2

    g, _ = make({m: [httpx2.ReadTimeout("slow")] * 3 for m in ("a", "b")}, ["a", "b"])
    with pytest.raises(LLMUnavailable):
        await g.generate(system="s", contents=[], tools=[], force_tool=False)
