"""Confidential client discovery, browser consent and token lifecycle."""

import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

from tests.conftest import TEST_PASSWORD

URI = "https://client.example/callback"
RESOURCE = "http://testserver/api/external/mcp"
AUTH = "/api/oauth/authorize"
TOKEN_URL = "/api/oauth/token"
VERIFIER = "a" * 48


async def register(authed):
    response = await authed.post(
        "/api/auth/tokens",
        json={
            "name": "Gemini",
            "mcp_only": True,
            "mcp_permissions": {"tasks": "read"},
            "oauth_redirect_uri": URI,
        },
    )
    assert response.status_code == 201
    return response.json()


def params(key):
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
    )
    return {
        "client_id": key["id"],
        "response_type": "code",
        "redirect_uri": URI,
        "scope": "mcp",
        "resource": RESOURCE,
        "state": "state & plus+",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }


async def consent(authed, key, decision="allow"):
    page = await authed.get(AUTH, params=params(key))
    assert page.status_code == 200 and "Gemini" in page.text and key["token"] not in page.text
    assert page.headers["referrer-policy"] == "strict-origin"
    handle = re.search('name="request_id" value="([^"]+)"', page.text)[1]
    data = {"request_id": handle, "decision": decision, "password": TEST_PASSWORD}
    for origin in ("null", "https://untrusted.example"):
        blocked = await authed.post(AUTH, data=data, headers={"Origin": origin})
        assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "bad_origin"
    response = await authed.post(AUTH, data=data, headers={"Origin": "http://testserver"})
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.status_code == 303
    redirect = response.headers["location"]
    assert redirect.startswith(URI + "?")
    values = parse_qs(urlsplit(redirect).query)
    assert values["state"] == ["state & plus+"]
    return values


async def test_oauth_roundtrip(authed):
    key = await register(authed)

    async def tools(raw):
        return await authed.post(
            RESOURCE,
            headers={
                "Authorization": "Bearer " + raw,
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )

    response = await tools(key["token"])
    assert response.status_code == 401
    location = re.search('resource_metadata="([^"]+)"', response.headers["www-authenticate"])[1]
    resource = (await authed.get(location)).json()
    assert resource["resource"] == RESOURCE
    meta = (
        await authed.get(
            resource["authorization_servers"][0] + "/.well-known/oauth-authorization-server"
        )
    ).json()
    assert meta["token_endpoint"] == "http://testserver" + TOKEN_URL
    code = (await consent(authed, key))["code"][0]
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": URI,
        "code_verifier": VERIFIER,
        "resource": RESOURCE,
    }
    credentials = (key["id"], key["token"])
    result = await authed.post(TOKEN_URL, auth=credentials, data=data)
    assert result.status_code == 200
    access = result.json()["access_token"]
    assert (await authed.post(TOKEN_URL, auth=credentials, data=data)).json()[
        "error"
    ] == "invalid_grant"
    assert (
        await authed.get("/api/tasks", headers={"Authorization": "Bearer " + access})
    ).status_code == 401
    app = authed._transport.app
    async with app.router.lifespan_context(app):
        listing = await tools(access)
        assert {item["name"] for item in listing.json()["result"]["tools"]} == {
            "list_tasks",
            "list_task_tags",
            "workspace_context",
            "list_projects",
        }
    refresh = {
        "grant_type": "refresh_token",
        "refresh_token": result.json()["refresh_token"],
        "client_id": key["id"],
        "client_secret": key["token"],
    }
    rotated = await authed.post(TOKEN_URL, data=refresh)
    assert rotated.status_code == 200
    assert (await tools(access)).status_code == 401
    assert (await authed.post(TOKEN_URL, data=refresh)).status_code == 400
    assert (await authed.delete("/api/auth/tokens/" + key["id"])).status_code == 204
    assert (await tools(rotated.json()["access_token"])).status_code == 401
    refresh["refresh_token"] = rotated.json()["refresh_token"]
    assert (await authed.post(TOKEN_URL, data=refresh)).status_code == 401


async def test_oauth_rejects_invalid_requests(authed):
    key = await register(authed)
    for change in ({"redirect_uri": URI + "/other"}, {"code_challenge_method": "plain"}):
        assert (await authed.get(AUTH, params={**params(key), **change})).status_code == 400
    assert (await consent(authed, key, "deny"))["error"] == ["access_denied"]
    data = {
        "grant_type": "authorization_code",
        "code": (await consent(authed, key))["code"][0],
        "client_id": key["id"],
        "client_secret": "incorrect",
        "redirect_uri": URI,
        "code_verifier": "b" * 48,
    }
    assert (await authed.post(TOKEN_URL, data=data)).status_code == 401
    data["client_secret"] = key["token"]
    assert (await authed.post(TOKEN_URL, data=data)).json()["error"] == "invalid_grant"


async def test_oauth_consent_binding_and_confidential_client(authed):
    key = await register(authed)
    query = params(key)
    del query["code_challenge"]
    del query["code_challenge_method"]

    async def begin():
        page = await authed.get(AUTH, params=query)
        return re.search('name="request_id" value="([^"]+)"', page.text)[1]

    data = {"request_id": await begin(), "decision": "allow", "password": TEST_PASSWORD}
    authed.cookies.clear()
    assert (await authed.post(AUTH, data=data)).status_code == 400
    data["request_id"] = await begin()
    allowed = await authed.post(AUTH, data=data)
    assert allowed.status_code == 303
    assert (await authed.post(AUTH, data=data)).status_code == 400
    code = parse_qs(urlsplit(allowed.headers["location"]).query)["code"][0]
    result = await authed.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": key["id"],
            "client_secret": key["token"],
            "redirect_uri": URI,
        },
    )
    assert result.status_code == 200
