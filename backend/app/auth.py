"""Password hashing, JWT issue/verify, and the FastAPI `current_user` dependency.

Identity is derived only from a verified bearer token, never from request arguments.
"""

import secrets
import time
from typing import Annotated, Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User

TOKEN_SCOPE = "twiggy"

_hasher = PasswordHasher()
# Used to equalize timing when the email doesn't exist.
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: str, *, is_eval: bool, ttl_seconds: int | None = None) -> str:
    s = get_settings()
    if ttl_seconds is None:
        hours = s.eval_token_ttl_hours if is_eval else s.user_token_ttl_hours
        ttl_seconds = hours * 3600
    now = int(time.time())
    claims = {
        "sub": user_id,
        "iss": s.api_base_url,
        "aud": s.mcp_resource_url,
        "iat": now,
        "exp": now + ttl_seconds,
        "jti": secrets.token_urlsafe(12),
        "scope": TOKEN_SCOPE,
        "typ": "eval" if is_eval else "user",
    }
    return jwt.encode(claims, s.jwt_secret, algorithm=s.jwt_algorithm)


class InvalidToken(Exception):
    pass


def decode_access_token(token: str) -> dict[str, Any]:
    s = get_settings()
    try:
        claims = jwt.decode(
            token,
            s.jwt_secret,
            algorithms=[s.jwt_algorithm],
            audience=s.mcp_resource_url,
            issuer=s.api_base_url,
            options={"require": ["sub", "exp", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc
    if claims.get("scope") != TOKEN_SCOPE:
        raise InvalidToken("missing scope")
    return claims


_bearer = HTTPBearer(auto_error=False)

# scope="function": commit/rollback runs BEFORE the response is sent. With the default ("request")
# scope the commit would happen after the client already has the response, so a client that uses a
# freshly issued token immediately could race the commit and get a 401.
DbSession = Annotated[Session, Depends(get_db, scope="function")]


def _unauthorized(detail: str = "Invalid or missing bearer token") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                         detail={"ok": False, "error_code": "UNAUTHORIZED", "message": detail},
                         headers={"WWW-Authenticate": "Bearer"})


def current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: DbSession,
) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _unauthorized()
    try:
        claims = decode_access_token(creds.credentials)
    except InvalidToken:
        raise _unauthorized() from None
    user = db.get(User, claims["sub"])
    if user is None:
        raise _unauthorized()
    return user


CurrentUser = Annotated[User, Depends(current_user)]
