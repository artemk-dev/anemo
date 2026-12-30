from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from tests.conftest import requires_db

pytestmark = requires_db


async def _create_fake(client, **extra):
    body = {"name": "Fake", "type": "fake", **extra}
    r = await client.post("/api/providers", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def test_api_key_is_encrypted_and_never_returned(authed):
    r = await authed.post(
        "/api/providers",
        json={
            "name": "OR",
            "type": "openrouter",
            "api_key": "sk-or-v1-supersecret1234",
            "headers": {"X-Custom": "hidden-value"},
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["api_key_masked"] == "••••1234"
    assert body["header_names"] == ["X-Custom"]
    assert "supersecret" not in r.text and "hidden-value" not in r.text
    listing = (await authed.get("/api/providers")).text
    assert "supersecret" not in listing

    from app.core.db import get_sessionmaker
    from app.features.secrets.models import Secret

    async with get_sessionmaker()() as db:
        for secret in await db.scalars(select(Secret)):
            assert b"supersecret" not in secret.ciphertext
            assert b"hidden-value" not in secret.ciphertext


async def test_provider_changes_need_recent_password(authed):
    from app.core.db import get_sessionmaker
    from app.features.auth.models import AuthSession

    async with get_sessionmaker()() as db:
        await db.execute(
            update(AuthSession).values(reauth_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await db.commit()
    r = await authed.post("/api/providers", json={"name": "X", "type": "fake"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "reauth_required"


async def test_discover_import_and_test_model(authed):
    provider = await _create_fake(authed)
    pid = provider["id"]
    assert (await authed.post(f"/api/providers/{pid}/test")).json()["ok"] is True

    found = (await authed.get(f"/api/providers/{pid}/discover")).json()
    keys = {m["model_key"] for m in found}
    assert keys == {"echo", "reasoning", "slow", "agent", "busy", "embed"}

    models = (
        await authed.post(f"/api/providers/{pid}/models/import", json={"model_keys": ["echo"]})
    ).json()
    assert [m["model_key"] for m in models] == ["echo"]

    result = (await authed.post(f"/api/models/{models[0]['id']}/test")).json()
    assert result["ok"] is True
    assert "OK" in result["detail"]


async def test_default_model_routing(authed):
    from app.core.db import get_sessionmaker
    from app.providers.router import NoModelAvailable, RouteRequest, resolve

    pid = (await _create_fake(authed))["id"]
    models = (
        await authed.post(
            f"/api/providers/{pid}/models/import", json={"model_keys": ["echo", "reasoning"]}
        )
    ).json()
    by_key = {m["model_key"]: m["id"] for m in models}

    async with get_sessionmaker()() as db:
        try:
            await resolve(db, RouteRequest(task="chat"))
            raise AssertionError("expected NoModelAvailable")
        except NoModelAvailable:
            pass

    r = await authed.put("/api/settings/models", json={"chat": by_key["echo"]})
    assert r.status_code == 200
    status = (await authed.get("/api/setup/status")).json()
    assert status == {
        "has_provider": True, "has_model": True, "has_chat_default": True, "offer_setup": False,
    }  # fmt: skip

    async with get_sessionmaker()() as db:
        plan = await resolve(db, RouteRequest(task="title"))  # falls back to chat default
        assert [m.model_key for m in plan] == ["echo"]
        plan = await resolve(
            db,
            RouteRequest(
                task="chat",
                required_capabilities=frozenset({"reasoning"}),
                explicit_model_id=__import__("uuid").UUID(by_key["reasoning"]),
            ),
        )
        assert plan[0].model_key == "reasoning"

    await authed.patch(f"/api/models/{by_key['echo']}", json={"enabled": False})
    async with get_sessionmaker()() as db:
        try:
            await resolve(db, RouteRequest(task="chat"))
            raise AssertionError("disabled model must not be used")
        except NoModelAvailable as exc:
            assert "disabled" in exc.message

    # An explicitly picked model that can't be used fails instead of being swapped.
    await authed.put("/api/settings/models", json={"chat": by_key["reasoning"]})
    await authed.patch(f"/api/providers/{pid}", json={"enabled": False})
    async with get_sessionmaker()() as db:
        try:
            await resolve(
                db,
                RouteRequest(
                    task="chat", explicit_model_id=__import__("uuid").UUID(by_key["echo"])
                ),
            )
            raise AssertionError("an unusable explicit model must not be replaced")
        except NoModelAvailable as exc:
            assert "selected model" in exc.message
            assert "provider" in exc.message


async def test_delete_provider_removes_models_and_secrets(authed):
    from app.core.db import get_sessionmaker
    from app.features.secrets.models import Secret

    r = await authed.post(
        "/api/providers", json={"name": "F", "type": "fake", "api_key": "abcd-secret-9999"}
    )
    pid = r.json()["id"]
    await authed.post(f"/api/providers/{pid}/models/import", json={"model_keys": ["echo"]})
    assert (await authed.delete(f"/api/providers/{pid}")).status_code == 204
    assert (await authed.get("/api/models")).json() == []
    async with get_sessionmaker()() as db:
        assert list(await db.scalars(select(Secret))) == []


async def test_testing_a_subscription_model_reports_the_runner_not_a_missing_container(authed):
    """Only the worker can reach the claude-runner, so the app cannot send the model a
    request; it used to say "the container is not running" whatever its state."""
    import json

    from app import claude_runner_client
    from app.core.redis import get_redis

    r = await authed.post("/api/providers", json={"name": "Claude Max", "type": "claude_code"})
    pid = r.json()["id"]
    (model,) = (
        await authed.post(
            f"/api/providers/{pid}/models/import", json={"model_keys": ["claude-fable-5-2"]}
        )
    ).json()
    url = f"/api/models/{model['id']}/test"

    status = {"running": True, "logged_in": True, "auth_method": "claude.ai"}
    await get_redis().set(
        claude_runner_client.STATUS_KEY, json.dumps({**status, "cli_version": "2.1.321"})
    )
    result = (await authed.post(url)).json()
    assert result["ok"] is True
    assert result["message"] == "Signed in with a Claude subscription (Claude Code 2.1.321)."
    assert "can't be tried from here" in result["detail"]

    await get_redis().set(
        claude_runner_client.STATUS_KEY, json.dumps({**status, "logged_in": False})
    )
    result = (await authed.post(url)).json()
    assert result["ok"] is False and "not signed in" in result["message"]

    await get_redis().delete(claude_runner_client.STATUS_KEY)
    result = (await authed.post(url)).json()
    assert result["ok"] is False and "not running" in result["message"]


async def test_the_runner_status_is_announced_only_when_it_changes(monkeypatch):
    """Settings refreshes on claude_code.status instead of asking every 15 s."""
    from app import claude_runner_client as runner
    from app.core.redis import get_redis

    sent: list[str] = []

    async def spy(event_type: str, data: object) -> None:
        sent.append(event_type)

    status = {"logged_in": True, "auth_method": "oauth", "cli_version": "2.0"}

    async def health() -> dict:
        return dict(status)

    monkeypatch.setattr("app.events.bus.publish_global", spy)
    monkeypatch.setattr(runner, "available", lambda: True)
    monkeypatch.setattr(runner, "health", health)
    await get_redis().delete(runner.STATUS_KEY)

    await runner.publish_status()
    await runner.publish_status()  # the same: nothing new to say
    assert sent == ["claude_code.status"]
    status["logged_in"] = False
    await runner.publish_status()
    assert sent == ["claude_code.status", "claude_code.status"]
    monkeypatch.setattr(runner, "available", lambda: False)
    await runner.publish_status()
    await runner.publish_status()
    assert len(sent) == 3


async def test_subscription_models_come_from_claude_code(authed, monkeypatch):
    """A model Claude Code starts to offer can be added without a change to Anemo."""
    import httpx

    from app import claude_runner_client as runner
    from app.core.redis import get_redis

    await get_redis().delete(runner.STATUS_KEY, runner.MODELS_KEY)
    offered = ["claude-opus-7", "claude-sonnet-6-1"]
    logged_in = True
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/health":
            return httpx.Response(200, json={"logged_in": logged_in, "auth_method": "claude.ai"})
        assert request.headers["authorization"] == "Bearer t"
        if not offered:
            return httpx.Response(404)  # a runner image from before /models
        return httpx.Response(200, json={"models": [{"model_key": k} for k in offered]})

    monkeypatch.setattr(
        runner, "override", lambda: ("http://runner", "t", httpx.MockTransport(answer))
    )
    pid = (
        await authed.post("/api/providers", json={"name": "Claude", "type": "claude_code"})
    ).json()["id"]

    async def listed() -> dict[str, str]:
        found = (await authed.get(f"/api/providers/{pid}/discover")).json()
        return {m["model_key"]: m["display_name"] for m in found}

    assert "claude-opus-5-6" in await listed()  # nothing seen yet: the built-in list

    logged_in = False
    await runner.publish_status()
    assert asked == ["/health"]  # not signed in: no list to ask for

    logged_in = True
    await runner.publish_status()
    assert await listed() == {
        "claude-opus-7": "Claude Opus 7 (subscription)",
        "claude-sonnet-6-1": "Claude Sonnet 6.1 (subscription)",
    }
    r = await authed.post(
        f"/api/providers/{pid}/models/import", json={"model_keys": ["claude-opus-7"]}
    )
    assert r.status_code in (200, 201), r.text

    offered.clear()
    await runner.publish_status()  # an answer without models keeps the last list
    assert "claude-opus-7" in await listed()

    monkeypatch.setattr(runner, "available", lambda: False)
    await runner.publish_status()
    assert "claude-opus-5-6" in await listed()


async def test_model_context_window_compaction_and_compact_tools_crud(authed):
    pid = (await _create_fake(authed))["id"]
    r = await authed.post(
        "/api/models",
        json={
            "provider_id": pid,
            "model_key": "local-27b",
            "context_window": 256_000,
            "max_output": 16_000,
            "compact_at_tokens": 180_000,
            "compact_tools": True,
        },
    )
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["context_window"] == 256_000
    assert m["max_output"] == 16_000
    assert m["compact_at_tokens"] == 180_000
    assert m["compact_tools"] is True

    # Rejects too-low compaction threshold.
    bad = await authed.patch(f"/api/models/{m['id']}", json={"compact_at_tokens": 1_000})
    assert bad.status_code == 422

    # Clearing nullable fields to None and toggling compact_tools off persists cleanly.
    patched = await authed.patch(
        f"/api/models/{m['id']}",
        json={
            "context_window": None,
            "max_output": None,
            "compact_at_tokens": None,
            "compact_tools": False,
        },
    )
    assert patched.status_code == 200, patched.text
    out = patched.json()
    assert out["context_window"] is None
    assert out["max_output"] is None
    assert out["compact_at_tokens"] is None
    assert out["compact_tools"] is False
