"""MCP authorization code flow for manually registered confidential clients."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from html import escape
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.api.deps import Db, client_ip
from app.core.config import get_settings
from app.core.redis import get_redis
from app.features.auth import service as auth
from app.features.auth.models import ApiToken

router = APIRouter(include_in_schema=False)
RESOURCE = "/api/external/mcp"
METADATA = "/.well-known/oauth-protected-resource"
AUTHORIZE = "/api/oauth/authorize"
EXCHANGE_PATH = "/api/oauth/token"
HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    ),
}


def issuer() -> str:
    return get_settings().public_url.rstrip("/")


def challenge() -> str:
    return f'Bearer resource_metadata="{issuer()}{METADATA}{RESOURCE}", scope="mcp"'


@router.get(METADATA)
@router.get(METADATA + RESOURCE)
async def resource_metadata() -> JSONResponse:
    return JSONResponse(
        {
            "resource": issuer() + RESOURCE,
            "authorization_servers": [issuer()],
            "scopes_supported": ["mcp"],
            "bearer_methods_supported": ["header"],
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


@router.get("/.well-known/oauth-authorization-server")
async def metadata() -> JSONResponse:
    return JSONResponse(
        {
            "issuer": issuer(),
            "authorization_endpoint": issuer() + AUTHORIZE,
            "token_endpoint": issuer() + EXCHANGE_PATH,
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["mcp"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


def error(code: str) -> JSONResponse:
    headers = HEADERS.copy()
    if code == "invalid_client":
        headers["WWW-Authenticate"] = 'Basic realm="Anemo"'
    return JSONResponse(
        {"error": code}, status_code=401 if code == "invalid_client" else 400, headers=headers
    )


async def lookup(db: Db, client_id: str, *, lock: bool = False) -> ApiToken | None:
    try:
        key = UUID(client_id)
    except ValueError:
        return None
    client = await db.get(ApiToken, key, with_for_update=lock)
    if client and client.oauth_redirect_uri and client.mcp_permissions and str(key) == client_id:
        return client
    return None


async def stash(kind: str, data: dict[str, str], ttl: int) -> str:
    handle = secrets.token_urlsafe(32)
    await get_redis().set(f"mcp:{kind}:{auth.hash_token(handle)}", json.dumps(data), ex=ttl)
    return handle


async def consume(kind: str, handle: str) -> dict[str, str]:
    raw = await get_redis().getdel(f"mcp:{kind}:{auth.hash_token(handle)}")
    return dict(json.loads(raw)) if raw else {}


def callback(uri: str, state: str, **values: str) -> RedirectResponse:
    if state:
        values["state"] = state
    return RedirectResponse(
        uri + ("&" if "?" in uri else "?") + urlencode(values), 303, headers=HEADERS
    )


@router.get(AUTHORIZE)
async def authorize(request: Request, db: Db) -> Response:
    q = request.query_params
    if len(q.multi_items()) != len(q):
        return error("invalid_request")
    client = await lookup(db, q.get("client_id", ""))
    if client is None or q.get("redirect_uri") != client.oauth_redirect_uri:
        return error("invalid_request")
    uri = str(client.oauth_redirect_uri)
    state = q.get("state", "")
    if q.get("response_type") != "code":
        return callback(uri, state, error="unsupported_response_type")
    if q.get("resource", issuer() + RESOURCE) != issuer() + RESOURCE:
        return callback(uri, state, error="invalid_target")
    if q.get("scope", "mcp").strip() not in ("", "mcp"):
        return callback(uri, state, error="invalid_scope")
    pkce = q.get("code_challenge", "")
    if "code_challenge" in q or "code_challenge_method" in q:
        if q.get("code_challenge_method") != "S256" or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", pkce):
            return error("invalid_request")
    csrf = secrets.token_urlsafe(32)
    handle = await stash(
        "consent",
        {
            "client": str(client.id),
            "state": state,
            "pkce": pkce,
            "redirect": uri,
            "csrf": auth.hash_token(csrf),
            "issuer": issuer(),
            "permissions": json.dumps(client.mcp_permissions, sort_keys=True),
        },
        600,
    )
    items = "".join(
        f"<li>{escape(k.title())} — {escape(v)}</li>"
        for k, v in (client.mcp_permissions or {}).items()
        if v != "off"
    )
    page = HTMLResponse(
        f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect to Anemo</title><style>
body{{font:16px/1.55 system-ui;max-width:28rem;margin:8vh auto;padding:1rem;
color-scheme:light dark}}
input,button{{padding:.75rem;border:1px solid #888;border-radius:.5rem;font:inherit}}
input{{width:100%;box-sizing:border-box;margin:.4rem 0 1rem}}
button{{cursor:pointer}}button[value=allow]{{background:#2563eb;color:white;border:0}}
small{{overflow-wrap:anywhere}}li{{text-transform:capitalize}}
</style><main><strong>Anemo · MCP</strong><h1>Connect {escape(client.name)}?</h1>
<p>This app will have the following access to your workspace.</p><ul>{items}</ul>
<p>Continue only if you started this connection and trust the callback address.<br>
<small>{escape(uri)}</small></p>
<form method="post" action="{AUTHORIZE}">
<input type="hidden" name="request_id" value="{handle}">
<label>Confirm with your Anemo password<input type="password" name="password"
autocomplete="current-password" required maxlength="500"></label>
<button name="decision" value="allow">Allow access</button>
<button name="decision" value="deny" formnovalidate>Cancel</button></form></main></html>""",
        # no-referrer makes browsers send Origin: null on the form POST. Keep the
        # origin for CSRF validation without exposing the authorization query string.
        headers={**HEADERS, "Referrer-Policy": "strict-origin"},
    )
    page.set_cookie(
        "anemo_consent",
        csrf,
        max_age=600,
        httponly=True,
        secure=issuer().startswith("https://"),
        samesite="lax",
        path=AUTHORIZE,
    )
    return page


async def fields(request: Request) -> dict[str, str]:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/x-www-form-urlencoded"
    ):
        return {}
    form = await request.form()
    if len(form.multi_items()) != len(form):
        return {}
    return {k: str(v) for k, v in form.items()}


@router.post(AUTHORIZE)
async def approve(request: Request, db: Db) -> Response:
    form = await fields(request)
    data = await consume("consent", form.get("request_id", ""))
    cookie = request.cookies.get("anemo_consent", "")
    if not cookie or data.get("csrf") != auth.hash_token(cookie) or data.get("issuer") != issuer():
        return error("invalid_request")
    client = await lookup(db, data["client"])
    if (
        client is None
        or client.oauth_redirect_uri != data["redirect"]
        or data["permissions"] != json.dumps(client.mcp_permissions, sort_keys=True)
    ):
        return error("invalid_request")
    if form.get("decision") != "allow":
        return callback(data["redirect"], data["state"], error="access_denied")
    ip = client_ip(request)
    await auth.check_rate_limit(ip)
    password = form.get("password", "")
    if not password or len(password) > 500 or not auth.verify_password(password):
        await auth.register_failure(ip)
        return HTMLResponse(
            "Password verification failed. Restart the connection in your app.",
            401,
            headers=HEADERS,
        )
    await auth.clear_failures(ip)
    code = await stash("code", data, 120)
    return callback(data["redirect"], data["state"], code=code)


@router.post(EXCHANGE_PATH)
async def exchange(request: Request, db: Db) -> Response:
    form = await fields(request)
    client_id = form.get("client_id", "")
    secret = form.get("client_secret", "")
    header = request.headers.get("authorization", "")
    if header:
        scheme, _, encoded = header.partition(" ")
        if secret or scheme.lower() != "basic":
            return error("invalid_client")
        try:
            identifier, secret = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except ValueError:
            return error("invalid_client")
        if client_id and client_id != identifier:
            return error("invalid_client")
        client_id = identifier
    client = await lookup(db, client_id, lock=True)
    if client is None or not hmac.compare_digest(client.token_hash, auth.hash_token(secret)):
        return error("invalid_client")
    if form.get("resource", issuer() + RESOURCE) != issuer() + RESOURCE:
        return error("invalid_target")
    if form.get("scope", "mcp").strip() not in ("", "mcp"):
        return error("invalid_scope")
    now = datetime.now(UTC)
    grant = form.get("grant_type")
    if grant == "authorization_code":
        data = await consume("code", form.get("code", ""))
        if (
            data.get("client") != client_id
            or form.get("redirect_uri") != client.oauth_redirect_uri
            or data.get("issuer") != issuer()
            or data.get("redirect") != client.oauth_redirect_uri
        ):
            return error("invalid_grant")
        if not data["pkce"] and "code_verifier" in form:
            return error("invalid_grant")
        if data["pkce"]:
            verifier = form.get("code_verifier", "")
            if not re.fullmatch(r"[a-zA-Z0-9._~-]{43,128}", verifier):
                return error("invalid_grant")
            digest = hashlib.sha256(verifier.encode()).digest()
            if not hmac.compare_digest(
                base64.urlsafe_b64encode(digest).decode().rstrip("="), data["pkce"]
            ):
                return error("invalid_grant")
    elif grant == "refresh_token":
        if (
            not client.refresh_hash
            or not client.refresh_expires
            or client.refresh_expires <= now
            or not hmac.compare_digest(
                client.refresh_hash, auth.hash_token(form.get("refresh_token", ""))
            )
        ):
            return error("invalid_grant")
    else:
        return error("unsupported_grant_type")
    access = "mcp_access_" + secrets.token_urlsafe(32)
    refresh = secrets.token_urlsafe(48)
    client.access_hash = auth.hash_token(access)
    client.access_expires = now + timedelta(hours=1)
    client.refresh_hash = auth.hash_token(refresh)
    client.refresh_expires = now + timedelta(days=90)
    await db.commit()
    return JSONResponse(
        {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": refresh,
            "scope": "mcp",
        },
        headers=HEADERS,
    )
