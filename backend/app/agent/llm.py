"""LLM adapter. The loop talks to a small protocol so tests can swap in a scripted fake."""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import httpx2  # google-genai's own HTTP stack; its timeouts are not httpx exceptions

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

log = logging.getLogger("twiggy.llm")


@dataclass
class Usage:
    prompt_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    model: str | None = None
    retries: int = 0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.output_tokens += other.output_tokens
        self.calls += other.calls
        self.retries += other.retries
        self.model = other.model or self.model

    def as_dict(self) -> dict[str, Any]:
        return {"prompt_tokens": self.prompt_tokens, "output_tokens": self.output_tokens,
                "llm_calls": self.calls, "retries": self.retries, "model": self.model}


@dataclass
class LLMReply:
    content: types.Content          # the model turn, kept verbatim (thought signatures must round-trip)
    function_calls: list[types.FunctionCall] = field(default_factory=list)
    text: str = ""
    usage: Usage = field(default_factory=Usage)


class LLM(Protocol):
    async def generate(self, *, system: str, contents: list[types.Content],
                       tools: list[types.FunctionDeclaration], force_tool: bool) -> LLMReply: ...


class LLMUnavailable(Exception):
    pass


_RETRYABLE = {429, 500, 503, 504}
# Network failures from either HTTP stack (read timeouts, dropped connections) count as a 504.
_NETWORK_ERRORS = (TimeoutError, httpx.TransportError, httpx2.TransportError)
_DEAD_MODELS: set[str] = set()


class GeminiLLM:
    def __init__(self, api_key: str, models: list[str], max_retries: int = 2, base_delay: float = 1.5,
                 temperature: float = 0.2, request_timeout_s: float = 20.0):
        if not api_key:
            raise LLMUnavailable("GEMINI_API_KEY is not set")
        self._client = genai.Client(api_key=api_key,
                                    http_options=types.HttpOptions(timeout=int(request_timeout_s * 1000)))
        self.models = [m for m in models if m]
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.temperature = temperature

    async def generate(self, *, system: str, contents: list[types.Content],
                       tools: list[types.FunctionDeclaration], force_tool: bool) -> LLMReply:
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=self.temperature,
            tools=[types.Tool(function_declarations=tools)],
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                mode=types.FunctionCallingConfigMode.ANY if force_tool else types.FunctionCallingConfigMode.AUTO)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        retries = 0
        last_err: Exception | None = None
        for round_ in range(self.max_retries + 1):
            live = [m for m in self.models if m not in _DEAD_MODELS]
            if not live:
                break
            for model in live:
                try:
                    resp = await self._client.aio.models.generate_content(model=model, contents=contents,
                                                                         config=config)
                except (genai_errors.APIError, *_NETWORK_ERRORS) as e:
                    last_err = e
                    code = getattr(e, "code", None) if isinstance(e, genai_errors.APIError) else 504
                    log.warning("gemini %s round %d failed: %s", model, round_ + 1, str(e)[:160])
                    if code == 404:
                        _DEAD_MODELS.add(model)  # retired / not available to this key: never try again
                        continue
                    if code in _RETRYABLE:
                        retries += 1
                        continue  # overloaded or rate-limited: try the next model right away
                    raise LLMUnavailable(str(e)) from e
                return self._reply(resp, model, retries)
            await asyncio.sleep(self.base_delay * (2 ** round_))
        raise LLMUnavailable(f"all models failed: {last_err}")

    @staticmethod
    def _reply(resp: types.GenerateContentResponse, model: str, retries: int) -> LLMReply:
        um = resp.usage_metadata
        usage = Usage(prompt_tokens=(um.prompt_token_count or 0) if um else 0,
                      output_tokens=((um.candidates_token_count or 0) + (um.thoughts_token_count or 0)) if um else 0,
                      calls=1, model=model, retries=retries)
        cand = resp.candidates[0] if resp.candidates else None
        content = cand.content if cand and cand.content else types.Content(role="model", parts=[])
        content.role = "model"
        calls = [p.function_call for p in (content.parts or []) if p.function_call]
        text = "".join(p.text for p in (content.parts or []) if p.text and not p.thought)
        return LLMReply(content=content, function_calls=calls, text=text, usage=usage)


def build_llm() -> LLM:
    from app.config import get_settings

    s = get_settings()
    models = [s.gemini_model] + [m.strip() for m in s.gemini_fallback_models.split(",") if m.strip()]
    return GeminiLLM(api_key=s.gemini_api_key or "", models=list(dict.fromkeys(models)))


def now_ms() -> float:
    return time.perf_counter() * 1000
