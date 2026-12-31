"""Going on with a thread on another engine (docs/specs/code-sessions.md §17): the thread
stays, the new CLI is told what happened so far, and going back resumes the old session."""

from typing import Any

import pytest

from app.features.code_sessions import handover
from tests.api.test_code_control import KEY, FakeSend, device_side, error_code, row  # noqa: F401
from tests.api.test_code_engines import _connect
from tests.api.test_code_sessions import SESSION, announce, init, result, say, send
from tests.api.test_extension_events import WsClient
from tests.conftest import requires_db

pytestmark = requires_db

SECOND = "20261124-111500-st02"
THIRD = "20261124-121500-st03"
ALL = ["code.commands", "code.options", "code.engines", "code.opencode"]


async def computer(authed: Any) -> WsClient:
    _, ws = await _connect(
        authed, capabilities=ALL, code_engines=["claude", "antigravity", "opencode"]
    )
    return ws


def answer(fake: FakeSend, key: str) -> None:
    fake.answers["code_start"] = {"job_id": key, "dir": "C:\\dev\\anemo", "project": "anemo"}


async def claude_job(ws: WsClient, *, state: str = "done") -> str:
    """The thread's first job, on Claude Code; its id."""
    await announce(ws, KEY, prompt="Fix the login", started="2026-11-24T10:15:00Z")
    await send(ws, (1, init()), (2, say("The token expired.")), (3, result()), key=KEY)
    await announce(ws, KEY, prompt="Fix the login", started="2026-11-24T10:15:00Z", state=state)
    return str((await row()).id)


async def test_another_engine_takes_the_thread_over(authed, device_side: FakeSend):  # noqa: F811
    ws = await computer(authed)
    first = await claude_job(ws)
    answer(device_side, SECOND)
    body = {"prompt": "Now add a test", "engine": "opencode", "model": "ollama/qwen3"}
    r = await authed.post(f"/api/code/jobs/{first}/follow-up", json=body)
    assert r.status_code == 201, r.text
    job = r.json()
    assert (job["engine"], job["switched_from"]) == ("opencode", "claude")
    assert (job["thread_id"], job["prompt"]) == (first, "Now add a test")
    assert job["resume_session"] is None and job["model"] == "ollama/qwen3"

    _, fields, _ = device_side.sent[-1]
    assert fields["engine"] == "opencode" and fields["resume_session"] is None
    assert fields["follow_job_id"] == KEY  # the same folder
    sent = fields["prompt"]
    assert "Fix the login" in sent and "The token expired." in sent
    assert sent.endswith("The user's next message:\n\nNow add a test")

    # The computer reports the prompt with the handover: the page keeps the user's own.
    await announce(ws, SECOND, prompt=sent, engine="opencode", started="2026-11-24T11:15:00Z")
    detail = (await authed.get(f"/api/code/jobs/{first}")).json()
    assert [j["prompt"] for j in detail["thread"]] == ["Fix the login", "Now add a test"]
    assert detail["thread"][1]["title"] == "Now add a test"

    # Back to Claude Code: its session goes on, told only what happened since.
    said = {"type": "text", "sessionID": "ses_1", "part": {"text": "Test added."}}
    done = {"type": "step_finish", "sessionID": "ses_1", "part": {"reason": "stop"}}
    await send(ws, (1, said), (2, done), key=SECOND)
    await announce(
        ws,
        SECOND,
        prompt=sent,
        engine="opencode",
        started="2026-11-24T11:15:00Z",
        state="done",
    )
    answer(device_side, THIRD)
    r = await authed.post(
        f"/api/code/jobs/{first}/follow-up", json={"prompt": "Review it", "engine": "claude"}
    )
    assert r.status_code == 201, r.text
    assert (r.json()["switched_from"], r.json()["thread_id"]) == ("opencode", first)
    _, fields, _ = device_side.sent[-1]
    assert fields["resume_session"] == SESSION and "engine" not in fields
    assert fields["model"] is None  # not the other engine's
    assert "Now add a test" in fields["prompt"] and "Test added." in fields["prompt"]
    assert "Fix the login" not in fields["prompt"]
    await ws.disconnect()


async def test_the_same_engine_just_follows_up(authed, device_side: FakeSend):  # noqa: F811
    ws = await computer(authed)
    first = await claude_job(ws)
    answer(device_side, SECOND)
    r = await authed.post(
        f"/api/code/jobs/{first}/follow-up", json={"prompt": "More", "engine": "claude"}
    )
    assert r.status_code == 201 and r.json()["switched_from"] is None
    assert device_side.sent[-1][1]["prompt"] == "More"
    assert device_side.sent[-1][1]["resume_session"] == SESSION
    await ws.disconnect()


async def test_a_job_without_a_session_can_be_taken_over(authed, device_side: FakeSend):  # noqa: F811
    ws = await computer(authed)
    await announce(ws, KEY, prompt="Fix it", state="exited_without_result")
    first = (await row()).id
    url = f"/api/code/jobs/{first}/follow-up"
    r = await authed.post(url, json={"prompt": "Go on"})
    assert (r.status_code, error_code(r)) == (409, "no_session")
    answer(device_side, SECOND)
    r = await authed.post(url, json={"prompt": "Go on", "engine": "antigravity"})
    assert r.status_code == 201, r.text
    assert "Fix it" in device_side.sent[-1][1]["prompt"]
    await ws.disconnect()


async def test_what_cant_take_over(authed, device_side: FakeSend):  # noqa: F811
    _, ws = await _connect(authed, code_engines=["claude"])
    first = await claude_job(ws)
    url = f"/api/code/jobs/{first}/follow-up"
    r = await authed.post(url, json={"prompt": "Go on", "engine": "antigravity"})
    assert (r.status_code, error_code(r)) == (409, "engine_unsupported")
    r = await authed.post(url, json={"prompt": "x" * 99_000, "engine": "antigravity"})
    assert (r.status_code, error_code(r)) == (422, "prompt_too_long")
    r = await authed.post(url, json={"prompt": "Go on", "engine": "vim"})
    assert r.status_code == 422
    # Nor as a message: a running job isn't stopped for one that can't be sent.
    await announce(ws, SECOND, started="2026-11-24T11:15:00Z")
    running = f"/api/code/jobs/{(await row(SECOND)).id}/messages"
    r = await authed.post(running, json={"prompt": "Go on", "engine": "opencode"})
    assert (r.status_code, error_code(r)) == (409, "engine_unsupported")
    r = await authed.post(running, json={"prompt": "x" * 99_000, "engine": "antigravity"})
    assert (r.status_code, error_code(r)) == (422, "prompt_too_long")
    # The engine it runs on already is no change: nothing to stop it for.
    r = await authed.post(running, json={"prompt": "Go on", "engine": "claude"})
    assert r.status_code == 201 and r.json()["engine"] is None
    assert not device_side.sent
    await ws.disconnect()


@pytest.mark.parametrize("state", ["running", "failed"])
async def test_a_message_can_switch_too(authed, device_side: FakeSend, state: str):  # noqa: F811
    ws = await computer(authed)
    await announce(ws, KEY, prompt="Fix the login", started="2026-11-24T10:15:00Z", state=state)
    await send(ws, (1, init()), (2, say("Working.")), key=KEY)
    first = await row()
    answer(device_side, SECOND)
    r = await authed.post(
        f"/api/code/jobs/{first.id}/messages", json={"prompt": "Go on", "engine": "opencode"}
    )
    assert r.status_code == 201 and r.json()["state"] == "followed_up", r.text
    actions = [a for a, _, _ in device_side.sent]
    # A running job is stopped first; a failed one doesn't hold the message.
    assert actions == (["code_cancel", "code_start"] if state == "running" else ["code_start"])
    assert device_side.sent[-1][1]["engine"] == "opencode"
    assert f"<{handover.TAG}>" in device_side.sent[-1][1]["prompt"]
    new = await row(SECOND)
    assert (new.thread_id, new.switched_from) == (first.thread_id, "claude")
    await ws.disconnect()
