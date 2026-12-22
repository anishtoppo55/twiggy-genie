"""Genie: a bounded tool-calling loop plus a deterministic approval state machine.

The LLM can search, edit the cart and *propose* an order. It never sees place_order. An order is placed only
when the customer explicitly approves the currently pending preview (button or a whole-message "yes"), and the
cart is unchanged since that preview. Totals above ₹2,000 need a second approval.
"""

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from google.genai import types

from app.agent.approval import is_affirmative, is_negative
from app.agent.llm import LLM, LLMUnavailable, Usage
from app.agent.mcp_client import EventSink, MCPSession, open_mcp, redact_args
from app.agent.prompts import HIDDEN_MCP_TOOLS, PSEUDO_TOOLS, TERMINAL_TOOLS, system_prompt
from app.db import session_scope
from app.models import Conversation, User
from app.services.users import profile_view

log = logging.getLogger("twiggy.genie")

MAX_HISTORY_CONTENTS = 40
MAX_TOOL_RESULT_CHARS = 12_000


@dataclass
class TurnResult:
    conversation_id: str
    kind: str  # clarify | recommend | preview | high_value_confirm | placed | refuse | info | error
    text: str
    cart: dict[str, Any] | None = None
    preview: dict[str, Any] | None = None
    order: dict[str, Any] | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"conversation_id": self.conversation_id, "kind": self.kind, "text": self.text, "cart": self.cart,
                "preview": self.preview, "order": self.order, "trace": self.trace, "usage": self.usage,
                "latency_ms": self.latency_ms}


class ConversationNotFound(Exception):
    pass


# --------------------------------------------------------------------------------------------------
# Persistence (sync DB work runs in a thread)
# --------------------------------------------------------------------------------------------------

def _load_state(user_id: str, conversation_id: str | None) -> tuple[str, dict[str, Any], dict[str, Any]]:
    with session_scope() as s:
        user = s.get(User, user_id)
        profile = profile_view(s, user)
        if conversation_id:
            conv = s.get(Conversation, conversation_id)
            if conv is None or conv.user_id != user_id:
                raise ConversationNotFound(conversation_id)
            return conv.id, dict(conv.state or {}), profile
        conv = Conversation(user_id=user_id, state={})
        s.add(conv)
        s.flush()
        return conv.id, {}, profile


def _save_state(user_id: str, conversation_id: str, state: dict[str, Any]) -> None:
    with session_scope() as s:
        conv = s.get(Conversation, conversation_id)
        if conv is not None and conv.user_id == user_id:
            conv.state = state


def _dump(c: types.Content) -> dict[str, Any]:
    return c.model_dump(mode="json", exclude_none=True)


def _trim(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep recent history, cutting only at a plain user message so call/response pairs stay intact."""
    if len(contents) <= MAX_HISTORY_CONTENTS:
        return contents
    for i in range(len(contents) - MAX_HISTORY_CONTENTS, len(contents)):
        c = contents[i]
        if c.get("role") == "user" and all("text" in p for p in c.get("parts", [])):
            return contents[i:]
    return contents[-MAX_HISTORY_CONTENTS:]


def _for_model(body: dict[str, Any]) -> dict[str, Any]:
    """Tool result as handed to the model: drop secrets, bound the size."""
    data = body.get("data")
    if isinstance(data, dict) and "confirmation_id" in data:
        data = {k: v for k, v in data.items() if k not in {"confirmation_id", "next_step"}}
        body = {**body, "data": data}
    text = json.dumps(body, ensure_ascii=False)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        body = {"ok": body.get("ok"), "error_code": body.get("error_code"),
                "message": "Result truncated; narrow the search.", "truncated_json": text[:MAX_TOOL_RESULT_CHARS]}
    return {"result": body}


# --------------------------------------------------------------------------------------------------
# Genie
# --------------------------------------------------------------------------------------------------

class Genie:
    def __init__(self, llm: LLM | None, mcp_url: str, max_tool_calls: int = 8, turn_timeout: float = 45.0):
        self.llm = llm
        self.mcp_url = mcp_url
        self.max_tool_calls = max_tool_calls
        self.turn_timeout = turn_timeout

    # ---- public entry points -------------------------------------------------------------------

    async def chat(self, user_id: str, token: str, message: str, conversation_id: str | None = None,
                   on_event: EventSink | None = None) -> TurnResult:
        """One customer turn. on_event (optional) receives tool_start/tool_end as each MCP call runs."""
        t0 = time.perf_counter()
        conv_id, state, profile = await asyncio.to_thread(_load_state, user_id, conversation_id)
        usage = Usage()
        async with open_mcp(self.mcp_url, token) as mcp:
            mcp.on_event = on_event
            try:
                async with asyncio.timeout(self.turn_timeout):
                    result = await self._chat(conv_id, state, profile, mcp, message.strip(), usage)
            except TimeoutError:
                # Keep the customer's words (and any limits they stated) in the history, so the next turn
                # still knows them. Without this, "under 300" in a timed-out turn was silently forgotten.
                text = "Sorry, that took too long. Please try again."
                self._remember_user(state, message.strip())
                self._remember_assistant(state, text)
                result = TurnResult(conv_id, "error", text)
            result.cart = await self._cart(mcp)
            result.trace = mcp.calls
        state["turns"] = int(state.get("turns", 0)) + 1
        await asyncio.to_thread(_save_state, user_id, conv_id, state)
        result.usage = usage.as_dict()
        result.latency_ms = round((time.perf_counter() - t0) * 1000)
        return result

    async def confirm(self, user_id: str, token: str, conversation_id: str, preview_id: str,
                      approve_high_value: bool = False) -> TurnResult:
        """Button approval. Equivalent to replying 'yes' to the pending preview, but bound to its preview_id."""
        t0 = time.perf_counter()
        conv_id, state, _ = await asyncio.to_thread(_load_state, user_id, conversation_id)
        async with open_mcp(self.mcp_url, token) as mcp:
            pending = state.get("pending")
            if not pending or pending.get("preview_id") != preview_id:
                result = TurnResult(conv_id, "info", "That preview is no longer active. Please review the "
                                                     "current cart and confirm the latest preview.")
            else:
                if approve_high_value and pending.get("stage") == "preview" and pending.get("requires_high_value"):
                    pending["stage"] = "high_value"  # the button flow shows both approvals together
                result = await self._approve(conv_id, state, mcp)
            result.cart = await self._cart(mcp)
            result.trace = mcp.calls
        self._remember_assistant(state, result.text)
        await asyncio.to_thread(_save_state, user_id, conv_id, state)
        result.latency_ms = round((time.perf_counter() - t0) * 1000)
        return result

    # ---- core ----------------------------------------------------------------------------------

    async def _chat(self, conv_id, state, profile, mcp: MCPSession, message: str, usage: Usage) -> TurnResult:
        pending = state.get("pending")
        if pending:
            if is_affirmative(message):
                self._remember_user(state, message)
                result = await self._approve(conv_id, state, mcp)
                self._remember_assistant(state, result.text)
                return result
            # Anything other than a clean "yes" withdraws the pending approval.
            state.pop("pending", None)
            if is_negative(message):
                self._remember_user(state, message)
                text = "Okay, I haven't placed the order. Your cart is unchanged; tell me what you'd like to change."
                self._remember_assistant(state, text)
                return TurnResult(conv_id, "info", text)

        if self.llm is None:
            return TurnResult(conv_id, "error", "Genie is not configured (no LLM available).")
        return await self._llm_turn(conv_id, state, profile, mcp, message, usage)

    async def _llm_turn(self, conv_id, state, profile, mcp: MCPSession, message: str, usage: Usage) -> TurnResult:
        contents = [types.Content.model_validate(c) for c in state.get("contents", [])]
        contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
        tools = await self._declarations(mcp)
        system = system_prompt(profile, datetime.now(UTC))
        mcp_calls = 0
        result: TurnResult | None = None

        for _ in range(self.max_tool_calls + 3):
            force = mcp_calls < self.max_tool_calls
            try:
                reply = await self.llm.generate(system=system, contents=contents, tools=tools, force_tool=force)
            except LLMUnavailable as e:
                log.warning("LLM unavailable: %s", e)
                result = TurnResult(conv_id, "error", "Genie's language model is temporarily unavailable. "
                                                      "Please try again in a moment.")
                break
            usage.add(reply.usage)
            contents.append(reply.content)

            if not reply.function_calls:
                result = TurnResult(conv_id, "info", reply.text or "How can I help with your order?")
                break

            responses: list[types.Part] = []
            for call in reply.function_calls:
                name, args = call.name, dict(call.args or {})
                if result is not None:  # a terminal call already ended the turn; ignore the rest
                    responses.append(self._fn_response(call, {"result": {"ok": False, "message": "ignored"}}))
                    continue
                if name in TERMINAL_TOOLS:
                    terminal, feedback = await self._terminal(conv_id, state, mcp, name, args, reply.text)
                    if terminal is not None:
                        result = terminal
                        responses.append(self._fn_response(call, {"result": {"ok": True}}))
                    else:
                        responses.append(self._fn_response(call, feedback))
                    continue
                if name in HIDDEN_MCP_TOOLS or name not in {t.name for t in tools}:
                    responses.append(self._fn_response(call, {"result": {
                        "ok": False, "error_code": "TOOL_NOT_AVAILABLE",
                        "message": "Use propose_order; the customer confirms orders themselves."}}))
                    continue
                if mcp_calls >= self.max_tool_calls:
                    responses.append(self._fn_response(call, {"result": {
                        "ok": False, "error_code": "TOOL_BUDGET_EXHAUSTED",
                        "message": "No more tool calls this turn. Answer with what you have."}}))
                    continue
                mcp_calls += 1
                body = await mcp.call(name, args)
                responses.append(self._fn_response(call, _for_model(body)))

            contents.append(types.Content(role="user", parts=responses))
            if result is not None:
                break
        if result is None:
            result = TurnResult(conv_id, "info", "I couldn't finish that within my step limit. Could you rephrase "
                                                 "or narrow it down?")

        state["contents"] = _trim([_dump(c) for c in contents])
        if result.kind == "clarify":
            state["clarifications"] = int(state.get("clarifications", 0)) + 1
        return result

    async def _terminal(self, conv_id, state, mcp: MCPSession, name: str, args: dict[str, Any],
                        stray_text: str) -> tuple[TurnResult | None, dict[str, Any]]:
        if name == "ask_user":
            q = (args.get("question") or stray_text or "Could you tell me a bit more?").strip()
            return TurnResult(conv_id, "clarify", q), {}
        if name == "final_answer":
            kind = args.get("kind") if args.get("kind") in {"recommend", "refuse", "info"} else "info"
            return TurnResult(conv_id, kind, (args.get("text") or stray_text or "").strip()), {}
        # propose_order: the server builds the preview; failures go back to the model to fix.
        preview_args = {"max_total_inr": args["max_total_inr"]} if args.get("max_total_inr") else {}
        body = await mcp.call("preview_order", preview_args, by="genie")
        if not body.get("ok"):
            return None, _for_model(body)
        return self._set_pending(conv_id, state, body["data"], (args.get("message") or "").strip()), {}

    def _set_pending(self, conv_id, state, preview: dict[str, Any], intro: str) -> TurnResult:
        pending = {
            "preview_id": str(uuid.uuid4()),
            "confirmation_id": preview["confirmation_id"],
            "cart_version": preview["cart_version"],
            "total_inr": preview["total_inr"],
            "requires_high_value": bool(preview["requires_high_value_approval"]),
            "stage": "preview",
            "expires_at": preview["expires_at"],
        }
        state["pending"] = pending
        lines = [f"{i['quantity']} × {i['name']} ({i['dish_id']}) ₹{i['line_total_inr']}" for i in preview["items"]]
        r = preview["restaurant"] or {}
        text = (f"{intro + chr(10) if intro else ''}Here's your order from {r.get('name')}:\n" + "\n".join(lines)
                + f"\nTotal: ₹{preview['total_inr']} · ETA about {preview['eta_minutes']} min.")
        warn = [w["message"] for w in preview.get("warnings", [])]
        if warn:
            text += "\nNote: " + " ".join(warn)
        text += "\nShall I place it? Reply yes to confirm, or tell me what to change."
        return TurnResult(conv_id, "preview", text, preview=self._public_preview(preview, pending))

    @staticmethod
    def _public_preview(preview: dict[str, Any], pending: dict[str, Any]) -> dict[str, Any]:
        p = {k: v for k, v in preview.items() if k not in {"confirmation_id", "next_step"}}
        p["preview_id"] = pending["preview_id"]
        p["stage"] = pending["stage"]
        return p

    async def _approve(self, conv_id, state, mcp: MCPSession) -> TurnResult:
        pending = state["pending"]
        cart = await mcp.call("view_cart", {}, by="genie")
        if not cart.get("ok") or cart["data"]["version"] != pending["cart_version"]:
            state.pop("pending", None)
            return await self._repreview(conv_id, state, mcp, "Your cart changed since the preview, so here's "
                                                               "the updated one.")
        if pending["requires_high_value"] and pending["stage"] == "preview":
            pending["stage"] = "high_value"
            text = (f"This order totals ₹{pending['total_inr']}, which is above ₹2,000. Please confirm once more "
                    "that you want to place it (reply yes), or tell me what to change.")
            return TurnResult(conv_id, "high_value_confirm", text,
                              preview={"preview_id": pending["preview_id"], "stage": "high_value",
                                       "total_inr": pending["total_inr"], "requires_high_value_approval": True})
        body = await mcp.call("place_order", {"confirmation_id": pending["confirmation_id"],
                                              "approve_high_value": pending["stage"] == "high_value"}, by="genie")
        if body.get("ok"):
            state.pop("pending", None)
            o = body["data"]
            state["last_order_id"] = o["order_id"]
            text = (f"Order placed! Order {o['order_id'][:8]} from {o['restaurant']['name']}, ₹{o['total_inr']}, "
                    f"status {o['status']}, arriving in about {o['eta_minutes']} min.")
            return TurnResult(conv_id, "placed", text, order=o)
        code = body.get("error_code")
        state.pop("pending", None)
        if code in {"CONFIRMATION_EXPIRED", "CART_CHANGED"}:
            return await self._repreview(conv_id, state, mcp, "That preview expired or the cart changed, so "
                                                               "here's a fresh one.")
        return TurnResult(conv_id, "info", f"I couldn't place the order: {body.get('message')} ({code}). "
                                           "Nothing was charged.")

    async def _repreview(self, conv_id, state, mcp: MCPSession, intro: str) -> TurnResult:
        body = await mcp.call("preview_order", {}, by="genie")
        if not body.get("ok"):
            return TurnResult(conv_id, "info", f"{intro.split(',')[0]}. I couldn't build a new preview: "
                                               f"{body.get('message')}")
        return self._set_pending(conv_id, state, body["data"], intro)

    # ---- helpers -------------------------------------------------------------------------------

    async def _declarations(self, mcp: MCPSession) -> list[types.FunctionDeclaration]:
        decls = [types.FunctionDeclaration(name=t.name, description=t.description or "",
                                           parameters_json_schema=t.input_schema)
                 for t in await mcp.list_tools() if t.name not in HIDDEN_MCP_TOOLS]
        decls += [types.FunctionDeclaration(**p) for p in PSEUDO_TOOLS]
        return decls

    @staticmethod
    def _fn_response(call: types.FunctionCall, response: dict[str, Any]) -> types.Part:
        return types.Part(function_response=types.FunctionResponse(name=call.name, id=call.id, response=response))

    async def _cart(self, mcp: MCPSession) -> dict[str, Any] | None:
        body = await mcp.call("view_cart", {}, by="system")
        return body.get("data") if body.get("ok") else None

    @staticmethod
    def _remember_user(state, text: str) -> None:
        state.setdefault("contents", []).append(_dump(types.Content(role="user", parts=[types.Part(text=text)])))

    @staticmethod
    def _remember_assistant(state, text: str) -> None:
        state.setdefault("contents", []).append(_dump(types.Content(role="model", parts=[types.Part(text=text)])))
        state["contents"] = _trim(state["contents"])


def redact_trace(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**t, "args": redact_args(t["args"])} for t in trace]


def check_conversation(user_id: str, conversation_id: str | None) -> None:
    """Raise ConversationNotFound unless the conversation exists and belongs to the user (None = new)."""
    if conversation_id is None:
        return
    with session_scope() as s:
        conv = s.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise ConversationNotFound(conversation_id)
