import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, format_sse_event
from pydantic import BaseModel, Field

from app.agent.loop import ConversationNotFound, Genie, check_conversation, redact_trace
from app.auth import CurrentUser

router = APIRouter(prefix="/api/genie", tags=["genie"])
_bearer = HTTPBearer(auto_error=False)
log = logging.getLogger("twiggy.genie")
# Turns keep running if the client disconnects mid-stream, so the conversation state is still saved.
_running: set[asyncio.Task] = set()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)


class ConfirmIn(BaseModel):
    conversation_id: str = Field(max_length=64)
    preview_id: str = Field(max_length=64)
    approve_high_value: bool = False


def _genie(request: Request) -> Genie:
    return request.app.state.genie_factory()


def _out(result) -> dict:
    d = result.as_dict()
    d["trace"] = redact_trace(d["trace"])
    return {"ok": True, **d}


@router.post("/chat")
async def chat(body: ChatIn, user: CurrentUser, request: Request,
               creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> dict:
    # The agent acts through /mcp with the caller's own token, so it has exactly the caller's permissions.
    try:
        result = await _genie(request).chat(user.id, creds.credentials, body.message, body.conversation_id)
    except ConversationNotFound:
        raise _not_found() from None
    return _out(result)


def _not_found() -> HTTPException:
    return HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "Conversation not found"})


@router.post("/chat/stream", responses={200: {"content": {"text/event-stream": {}}}})
async def chat_stream(body: ChatIn, user: CurrentUser, request: Request,
                      creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
                      ) -> EventSourceResponse:
    """Same turn as /chat, streamed as SSE: tool_start / tool_end per MCP call, then token chunks of the reply
    text, then final (the same body /chat returns). Tool events carry redacted args and a one-line summary."""
    user_id, token = user.id, creds.credentials
    try:
        await asyncio.to_thread(check_conversation, user_id, body.conversation_id)
    except ConversationNotFound:
        raise _not_found() from None

    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        queue.put_nowait((event, data))

    async def run() -> None:
        try:
            result = await _genie(request).chat(user_id, token, body.message, body.conversation_id, on_event=emit)
            final = _out(result)
            for chunk in re.findall(r"\S+\s*|\s+", result.text or ""):
                queue.put_nowait(("token", {"text": chunk}))
        except Exception:  # noqa: BLE001  (the stream has started; report as a final error event)
            log.exception("streamed genie turn failed")
            final = {"ok": False, "error_code": "INTERNAL_ERROR", "kind": "error",
                     "text": "Something went wrong. Please try again."}
        queue.put_nowait(("final", final))
        queue.put_nowait(None)

    async def events() -> AsyncIterator[bytes]:
        task = asyncio.create_task(run())
        _running.add(task)
        task.add_done_callback(_running.discard)
        while (item := await queue.get()) is not None:
            yield format_sse_event(event=item[0], data_str=json.dumps(item[1], ensure_ascii=False, default=str))

    # Errors above (401, 404, 422) are plain JSON responses; once streaming starts every outcome is an event.
    return EventSourceResponse(events(), headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/confirm")
async def confirm(body: ConfirmIn, user: CurrentUser, request: Request,
                  creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> dict:
    try:
        result = await _genie(request).confirm(user.id, creds.credentials, body.conversation_id, body.preview_id,
                                               body.approve_high_value)
    except ConversationNotFound:
        raise HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "Conversation not found"}) from None
    return _out(result)
