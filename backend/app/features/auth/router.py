import uuid
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import BrowserSession, CurrentSession, Db, RecentAuth, client_ip
from app.core.config import get_settings
from app.core.errors import NotFound, Unauthorized
from app.features.audit import service as audit
from app.features.auth import service as auth
from app.features.auth import tokens
from app.features.auth.models import ApiToken

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=500)


class PasswordIn(BaseModel):
    password: str = Field(max_length=500)


class MeOut(BaseModel):
    username: str
    session_id: uuid.UUID  # the API token's id when logged in with a token
    recent_auth: bool
    via: Literal["session", "token"] = "session"


class SessionOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool


def _set_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=s.session_days * 86400,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.post("/login", response_model=MeOut)
async def login(body: LoginIn, request: Request, response: Response, db: Db) -> MeOut:
    ip = client_ip(request)
    await auth.check_rate_limit(ip)
    if not auth.credentials_configured():
        raise Unauthorized("No admin credentials are configured on the server (see .env).")
    if not auth.verify_credentials(body.username, body.password):
        await auth.register_failure(ip)
        audit.record(db, "auth.login_failed", ip=ip, details={"username": body.username[:100]})
        await db.commit()
        raise Unauthorized("Wrong username or password")
    await auth.clear_failures(ip)
    session, token = await auth.create_session(
        db, ip=ip, user_agent=request.headers.get("user-agent")
    )
    audit.record(db, "auth.login", ip=ip, target_type="session", target_id=session.id)
    await db.commit()
    _set_cookie(response, token)
    return MeOut(username=get_settings().admin_username, session_id=session.id, recent_auth=True)


@router.post("/logout", status_code=204)
async def logout(session: BrowserSession, response: Response, db: Db) -> None:
    await auth.revoke_session(db, session.id)
    await db.commit()
    response.delete_cookie(auth.COOKIE_NAME, path="/")


@router.get("/me", response_model=MeOut)
async def me(session: CurrentSession, request: Request, response: Response) -> MeOut:
    # The session's expiry slides while the app is used; give the cookie the same new
    # lifetime, or the browser drops it 30 days after login whatever happened since.
    token = request.cookies.get(auth.COOKIE_NAME)
    if token:
        _set_cookie(response, token)
    return MeOut(
        username=get_settings().admin_username,
        session_id=session.id,
        recent_auth=auth.has_recent_auth(session),
        via="token" if session.token_id else "session",
    )


@router.post("/reauth", response_model=MeOut)
async def reauth(body: PasswordIn, request: Request, session: BrowserSession, db: Db) -> MeOut:
    ip = client_ip(request)
    await auth.check_rate_limit(ip)
    if not auth.verify_password(body.password):
        await auth.register_failure(ip)
        raise Unauthorized("Wrong password", code="wrong_password")
    auth.mark_reauthenticated(session)
    await db.commit()
    return MeOut(username=get_settings().admin_username, session_id=session.id, recent_auth=True)


@router.get("/sessions", response_model=list[SessionOut])
async def sessions(session: BrowserSession, db: Db) -> list[SessionOut]:
    rows = await auth.list_sessions(db)
    return [
        SessionOut(
            id=r.id,
            created_at=r.created_at,
            last_seen_at=r.last_seen_at,
            ip=r.ip,
            user_agent=r.user_agent,
            current=r.id == session.id,
        )
        for r in rows
    ]


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke(session_id: uuid.UUID, session: BrowserSession, db: Db) -> None:
    rows = await auth.list_sessions(db)
    if not any(r.id == session_id for r in rows):
        raise NotFound("Session not found")
    await auth.revoke_session(db, session_id)
    audit.record(db, "auth.session_revoked", target_type="session", target_id=session_id)
    await db.commit()


# -- API tokens (features/auth/tokens.py) ------------------------------------------------


Access = Literal["off", "read", "create", "edit"]


class McpPermissions(BaseModel, extra="forbid"):
    notes: Access = "off"
    tasks: Access = "off"
    memories: Access = "off"
    calendar: Literal["off", "read", "create", "edit", "cancel"] = "off"

    @model_validator(mode="after")
    def nonempty(self) -> "McpPermissions":
        if set(self.model_dump().values()) == {"off"}:
            raise ValueError("Choose at least one permission or revoke the key")
        return self


class TokenIn(BaseModel, extra="forbid"):
    oauth_redirect_uri: str | None = Field(None, max_length=2048)
    mcp_permissions: McpPermissions | None = None
    mcp_only: bool = False
    name: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_access(self) -> "TokenIn":
        if self.oauth_redirect_uri is not None:
            uri = self.oauth_redirect_uri
            parsed = urlsplit(uri)
            if (
                not self.mcp_only
                or not self.mcp_permissions
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or "#" in uri
                or "\\" in uri
                or not uri.isascii()
                or any(ord(c) <= 32 or ord(c) == 127 for c in uri)
            ):
                raise ValueError("OAuth requires MCP permissions and an exact HTTPS redirect URI")
        if self.mcp_permissions is not None:
            if not self.mcp_only:
                raise ValueError("Permissions require an MCP-only key")
        elif self.mcp_only:
            # Compatibility with clients predating granular permissions.
            self.mcp_permissions = McpPermissions(notes="edit", tasks="edit")
        return self


class TokenOut(BaseModel):
    oauth_redirect_uri: str | None = None
    mcp_permissions: McpPermissions | None = None
    id: uuid.UUID
    name: str
    prefix: str  # the first characters, to tell tokens apart
    created_at: datetime
    last_used_at: datetime | None
    last_used_ip: str | None
    current: bool = False  # the token this request was made with


class NewTokenOut(TokenOut):
    token: str  # shown once; only its hash is kept


def _token_out(token: object, current: uuid.UUID | None) -> TokenOut:
    out = TokenOut.model_validate(token, from_attributes=True)
    out.current = out.id == current
    return out


@router.get("/tokens", response_model=list[TokenOut])
async def list_tokens(session: CurrentSession, db: Db) -> list[TokenOut]:
    return [_token_out(t, session.token_id) for t in await tokens.list_all(db)]


@router.post("/tokens", response_model=NewTokenOut, status_code=201)
async def create_token(body: TokenIn, request: Request, _: RecentAuth, db: Db) -> NewTokenOut:
    """A new token, for the browser extension or another device. Needs the password
    confirmed recently (a token is a login that lasts until it is revoked)."""
    token, raw = await tokens.create(
        db,
        body.name,
        mcp_permissions=body.mcp_permissions.model_dump() if body.mcp_permissions else None,
    )
    token.oauth_redirect_uri = body.oauth_redirect_uri
    audit.record(
        db,
        "auth.token_created",
        ip=client_ip(request),
        target_type="api_token",
        target_id=token.id,
        details={"name": token.name, "mcp_permissions": token.mcp_permissions},
    )
    await db.commit()
    await db.refresh(token)
    return NewTokenOut(**_token_out(token, None).model_dump(), token=raw)


@router.put("/tokens/{token_id}/mcp-permissions", response_model=TokenOut)
async def change_mcp_permissions(
    token_id: uuid.UUID, body: McpPermissions, request: Request, _: RecentAuth, db: Db
) -> TokenOut:
    """Replace the access levels for an existing MCP key. Omitted categories are off."""
    token = await db.get(ApiToken, token_id, with_for_update=True)
    if token is None or not token.prefix.startswith(tokens.MCP_PREFIX):
        raise NotFound("MCP key not found")
    token.mcp_permissions = body.model_dump()
    audit.record(
        db,
        "auth.mcp_permissions_changed",
        ip=client_ip(request),
        target_type="api_token",
        target_id=token.id,
        details={"name": token.name, "mcp_permissions": token.mcp_permissions},
    )
    result = _token_out(token, None)
    await db.commit()
    return result


@router.delete("/tokens/current", status_code=204)
async def revoke_current_token(request: Request, session: CurrentSession, db: Db) -> None:
    """Revoke the token this request is made with (the extension's "Disconnect")."""
    if session.token_id is None:
        raise NotFound("This request was not made with an API token")
    await _revoke_token(db, session.token_id, client_ip(request))


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_token(token_id: uuid.UUID, request: Request, _: BrowserSession, db: Db) -> None:
    await _revoke_token(db, token_id, client_ip(request))


async def _revoke_token(db: AsyncSession, token_id: uuid.UUID, ip: str) -> None:
    token = await tokens.revoke(db, token_id)
    audit.record(
        db,
        "auth.token_revoked",
        ip=ip,
        target_type="api_token",
        target_id=token_id,
        details={"name": token.name},
    )
    await db.commit()
