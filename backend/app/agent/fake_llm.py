"""Scripted LLM for deterministic tests.

Each step is either a list of (tool_name, args) calls, or a callable(contents, tools) -> list of calls,
so a script can react to earlier tool results.
"""

from collections.abc import Callable
from typing import Any

from google.genai import types

from app.agent.llm import LLMReply, Usage

Step = list[tuple[str, dict[str, Any]]] | Callable[[list[types.Content], list[types.FunctionDeclaration]],
                                                     list[tuple[str, dict[str, Any]]]]


class FakeLLM:
    def __init__(self, steps: list[Step]):
        self.steps = list(steps)
        self.seen_tools: list[list[str]] = []
        self.seen_contents: list[list[types.Content]] = []
        self.seen_system: list[str] = []

    async def generate(self, *, system, contents, tools, force_tool) -> LLMReply:
        self.seen_tools.append([t.name for t in tools])
        self.seen_contents.append(list(contents))
        self.seen_system.append(system)
        if not self.steps:
            calls = [("final_answer", {"kind": "info", "text": "(script exhausted)"})]
        else:
            step = self.steps.pop(0)
            calls = step(contents, tools) if callable(step) else step
        parts = [types.Part(function_call=types.FunctionCall(name=n, args=a, id=f"fake-{i}"))
                 for i, (n, a) in enumerate(calls)]
        content = types.Content(role="model", parts=parts)
        return LLMReply(content=content, function_calls=[p.function_call for p in parts],
                        usage=Usage(prompt_tokens=100, output_tokens=10, calls=1, model="fake"))


def last_tool_result(contents: list[types.Content], name: str) -> dict[str, Any] | None:
    for c in reversed(contents):
        for p in c.parts or []:
            if p.function_response and p.function_response.name == name:
                return p.function_response.response
    return None
