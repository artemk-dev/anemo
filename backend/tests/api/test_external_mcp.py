"""Inbound MCP over the SDK's real Streamable HTTP transport."""

from contextlib import asynccontextmanager

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.main_api import create_app

PATH = "/api/external/mcp"


async def test_mcp_scope_and_revocation(authed):
    async def issue(scoped):
        response = await authed.post(
            "/api/auth/tokens", json={"name": "assistant", "mcp_only": scoped}
        )
        assert response.status_code == 201
        return response.json()

    ordinary = await issue(False)
    key = await issue(True)
    headers = {"Authorization": f"Bearer {key['token']}"}
    assert (await authed.post(PATH)).status_code == 401
    for invalid in (ordinary["token"], "mcp_invalid"):
        assert (
            await authed.post(PATH, headers={"Authorization": f"Bearer {invalid}"})
        ).status_code == 401
    assert (await authed.get("/api/documents", headers=headers)).status_code == 401
    assert (await authed.delete("/api/auth/tokens/" + key["id"])).status_code == 204
    assert (await authed.post(PATH, headers=headers)).status_code == 401


async def test_workspace_roundtrip(authed):
    key = (
        await authed.post("/api/auth/tokens", json={"name": "assistant", "mcp_only": True})
    ).json()
    app = create_app()
    url = "http://testserver" + PATH
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + key["token"]},
        ) as http,
        streamable_http_client(url, http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as client,
    ):
        await client.initialize()
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {
            "list_notes",
            "search_notes",
            "append_note",
            "move_note",
            "set_note_tags",
            "workspace_context",
            "list_projects",
            "read_note",
            "create_note",
            "update_note",
            "list_tasks",
            "list_task_tags",
            "create_task",
            "update_task",
        }

        async def call(name, /, **kwargs):
            result = await client.call_tool(name, kwargs)
            assert not result.is_error, result.content
            return result.structured_content

        note = await call("create_note", title="Weekend", content="Walk")
        assert note["id"] in str(await call("list_notes", query="week"))
        initial = await call("read_note", note_id=note["id"])
        assert initial["content"] == "Walk"
        edit = {"note_id": note["id"], "base_hash": initial["hash"], "content": "Swim"}
        await call("update_note", **edit)
        stale = await client.call_tool("update_note", {**edit, "content": "Stale"})
        assert stale.is_error and "conflict_base_hash" in str(stale.content)
        assert (await authed.get("/api/documents/" + note["id"])).json()["content"] == "Swim"
        task = await call("create_task", title="Buy goggles")
        assert task["id"] in str(await call("list_tasks", query="goggles"))
        done = await call("update_task", task_id=task["id"], status="done")
        assert done["status"] == "done"
        await call("append_note", note_id=note["id"], content="\nPineapples")
        assert note["id"] in str(await call("search_notes", query="Pineapples"))
        moved = await call("move_note", note_id=note["id"], folder="Plans", name="Saturday")
        assert moved["path"] == "documents/Plans/Saturday.md"
        assert set(await call("workspace_context")) == {"notes", "tasks"}


async def test_invalid_permissions(authed):
    for scoped, permissions in [
        (True, {}),
        (True, {"notes": "cancel"}),
        (True, {"unknown": "edit"}),
        (False, {"tasks": "read"}),
    ]:
        response = await authed.post(
            "/api/auth/tokens",
            json={"name": "invalid", "mcp_only": scoped, "mcp_permissions": permissions},
        )
        assert response.status_code in (400, 422)


@asynccontextmanager
async def connection(authed, **permissions):
    response = await authed.post(
        "/api/auth/tokens",
        json={"name": "external", "mcp_only": True, "mcp_permissions": permissions},
    )
    assert response.status_code == 201
    key = response.json()
    listed = (await authed.get("/api/auth/tokens")).json()
    assert (
        next(t for t in listed if t["id"] == key["id"])["mcp_permissions"] == key["mcp_permissions"]
    )
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + key["token"]},
        ) as http,
        streamable_http_client("http://testserver" + PATH, http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as client,
    ):
        await client.initialize()
        yield client


async def test_limited_key(authed):
    async with connection(authed, memories="read", calendar="create") as client:
        assert {t.name for t in (await client.list_tools()).tools} == {
            "search_memories",
            "workspace_context",
            "list_projects",
            "list_events",
            "check_availability",
            "create_event",
        }
        for tool in (
            "create_memory",
            "read_note",
            "list_tasks",
            "list_task_tags",
            "reschedule_event",
            "categorize_event",
            "cancel_event",
        ):
            result = await client.call_tool(tool, {})
            assert result.is_error and "unavailable" in str(result.content)
        context = await client.call_tool("workspace_context", {})
        assert set(context.structured_content) == {"calendar", "memories"}


async def test_agenda_and_memories(authed):
    async with connection(authed, memories="edit", calendar="cancel", tasks="edit") as client:

        async def call(name, /, **kwargs):
            result = await client.call_tool(name, kwargs)
            assert not result.is_error, result.content
            return result.structured_content

        memory = await call("create_memory", content="I prefer green tea", kind="preference")
        await call("update_memory", memory_id=memory["id"], content="I prefer mint tea")
        assert "mint tea" in str(await call("search_memories", query="mint"))
        assert "mint tea" in str(await call("workspace_context", query="mint"))
        parent = await call("create_task", title="Plan trip", priority=3)
        sub = await call("create_task", title="Pack", parent_id=parent["id"])
        assert sub["parent_id"] == parent["id"]
        repeat = await call(
            "update_task",
            task_id=parent["id"],
            due_date="2030-04-01",
            due_time="10:00",
            remind_minutes=15,
            rrule="FREQ=WEEKLY",
        )
        assert repeat["priority"] == 3 and repeat["remind_minutes"] == 15
        start, end = "2030-04-01T10:00:00Z", "2030-04-01T11:00:00Z"
        slot = {"start": start, "end": end}
        event = await call("create_event", title="Planning", start_at=start, end_at=end)
        assert not (await call("check_availability", **slot))["available"]
        assert "Planning" in str(await call("list_events", **slot))
        await call(
            "reschedule_event",
            event_id=event["id"],
            start_at="2030-04-01T12:00:00Z",
            end_at="2030-04-01T13:00:00Z",
        )
        assert (await call("check_availability", **slot))["available"]
        await call("cancel_event", event_id=event["id"])
        series = await call(
            "create_event", title="Sync", start_at=start, end_at=end, rrule="FREQ=DAILY"
        )
        assert (await client.call_tool("cancel_event", {"event_id": series["id"]})).is_error
        await call("cancel_event", event_id=series["id"], original_start=start)
        assert (await call("check_availability", **slot))["available"]
        assert "Sync" in str(await call("list_events", start=start, end="2030-04-03T00:00:00Z"))


async def test_permission_changes_take_effect_on_next_request(authed):
    async with connection(authed, tasks="edit") as client:
        key = (await authed.get("/api/auth/tokens")).json()[0]
        path = f"/api/auth/tokens/{key['id']}/mcp-permissions"
        assert "create_task" in {t.name for t in (await client.list_tools()).tools}
        device = (await authed.post("/api/auth/tokens", json={"name": "device"})).json()
        headers = {"Authorization": "Bearer " + device["token"]}
        assert (
            await authed.put(path, headers=headers, json={"calendar": "cancel"})
        ).status_code == 403
        assert (await authed.put(path, json={"notes": "read"})).status_code == 200
        assert (await client.call_tool("create_task", {"title": "Forbidden"})).is_error
        assert set((await client.call_tool("workspace_context", {})).structured_content) == {
            "notes"
        }
        assert {t.name for t in (await client.list_tools()).tools} == {
            "list_notes",
            "read_note",
            "search_notes",
            "workspace_context",
            "list_projects",
        }


async def test_project_filing(authed):
    async def project(name):
        response = await authed.post(
            "/api/projects", json={"name": name, "instructions": "Internal text"}
        )
        assert response.status_code == 201
        return response.json()["id"]

    atlas = await project("Atlas")
    other = await project("Other")
    async with connection(
        authed, tasks="edit", notes="edit", calendar="edit", memories="read"
    ) as client:

        async def call(tool, **kwargs):
            result = await client.call_tool(tool, kwargs)
            assert not result.is_error, result.content
            return result.structured_content

        directory = await call("list_projects")
        assert atlas in str(directory) and "Atlas" in str(directory)
        assert "Internal text" not in str(directory)
        task = await call("create_task", title="Plan", project_id=atlas, tags=["#Launch", "launch"])
        assert task["project_id"] == atlas and task["tags"] == ["launch"]
        assert "launch" in str(await call("list_task_tags"))
        sub = await call("create_task", title="Sub", parent_id=task["id"])
        assert sub["project_id"] == atlas
        assert task["id"] in str(await call("list_tasks", project_id=atlas, tag="launch"))
        moved = await call("update_task", task_id=task["id"], project_id=other)
        assert moved["tags"] == ["launch"] and moved["project_id"] == other
        assert [row["id"] for row in (await call("list_tasks", project_id=atlas))["result"]] == [
            sub["id"]
        ]
        cleared = await call("update_task", task_id=task["id"], clear_project=True, tags=[])
        assert cleared["project_id"] is None and cleared["tags"] == []
        note = await call(
            "create_note",
            title="Launch",
            content="Milestones",
            folder="Plans",
            project_id=atlas,
            tags=["launch"],
        )
        assert note["path"].startswith("documents/atlas/Plans/") and note["project_id"] == atlas
        assert note["id"] in str(await call("search_notes", query="Milestones", project_id=atlas))
        assert note["id"] not in str(await call("list_notes", project_id=other))
        tagged = await call(
            "set_note_tags", note_id=note["id"], base_hash=note["hash"], tags=["draft"]
        )
        assert tagged["tags"] == ["draft"]
        assert (await call("move_note", note_id=note["id"], project_id=other))[
            "project_id"
        ] == other
        start, end = "2031-03-01T11:00:00Z", "2031-03-01T12:00:00Z"
        event = await call(
            "create_event",
            title="Review",
            project_id=atlas,
            start_at=start,
            end_at=end,
            tags=["launch"],
        )
        assert event["project_id"] == atlas and event["tags"] == ["launch"]
        assert event["id"] in str(await call("list_events", start=start, end=end, project_id=atlas))
        changed = await call(
            "categorize_event", event_id=event["id"], project_id=other, tags=["draft"]
        )
        assert changed["project_id"] == other and changed["tags"] == ["draft"]
        assert event["id"] not in str(
            await call("list_events", start=start, end=end, project_id=atlas)
        )
        context = await call("workspace_context", project_id=atlas)
        assert (
            "memories" not in context
            and context["notes"] == []
            and context["tasks"][0]["id"] == sub["id"]
        )
        assert (
            await client.call_tool(
                "create_note",
                {"title": "Outside", "content": "x", "folder": "../other", "project_id": atlas},
            )
        ).is_error
        assert (
            await client.call_tool("create_task", {"title": "Unknown", "project_id": event["id"]})
        ).is_error


async def test_memories_alone_do_not_grant_project_directory(authed):
    async with connection(authed, memories="read") as client:
        assert {t.name for t in (await client.list_tools()).tools} == {
            "search_memories",
            "workspace_context",
        }
        assert (await client.call_tool("list_projects", {})).is_error
