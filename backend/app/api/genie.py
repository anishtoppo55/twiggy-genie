from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.agent.loop import ConversationNotFound, Genie, redact_trace
from app.auth import CurrentUser

router = APIRouter(prefix="/api/genie", tags=["genie"])
_bearer = HTTPBearer(auto_error=False)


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
        raise HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "Conversation not found"}) from None
    return _out(result)


@router.post("/confirm")
async def confirm(body: ConfirmIn, user: CurrentUser, request: Request,
                  creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> dict:
    try:
        result = await _genie(request).confirm(user.id, creds.credentials, body.conversation_id, body.preview_id,
                                               body.approve_high_value)
    except ConversationNotFound:
        raise HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "Conversation not found"}) from None
    return _out(result)
