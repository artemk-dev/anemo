"""The images a job looked at (docs/specs/code-sessions.md §18): from the stored event when
it is whole, else from the computer once, kept after that, gone with the job."""

import base64
import io
import random
from datetime import UTC, datetime, timedelta
from typing import Any

from PIL import Image
from sqlalchemy import func, select

from app.core.db import get_sessionmaker
from app.features.attachments.models import Attachment
from app.features.code_sessions import service
from app.features.code_sessions.viewed_images import inline
from tests.api.test_code_control import KEY, FakeSend, device_side, error_code, row  # noqa: F401
from tests.api.test_code_engines import _connect
from tests.api.test_code_sessions import announce, send
from tests.conftest import requires_db

pytestmark = requires_db

CAN = ["code.engines", "code.view_images"]


def png(size: int = 20, *, noise: bool = False) -> str:
    data = random.Random(1).randbytes(size * size * 3) if noise else b"\xc8" * size * size * 3
    out = io.BytesIO()
    Image.frombytes("RGB", (size, size), data).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def read(*images: str) -> dict[str, Any]:
    """The event of a Read (or an MCP tool) that answered with images."""
    source = [{"type": "base64", "media_type": "image/png", "data": data} for data in images]
    content = [{"type": "text", "text": "ok"}, *({"type": "image", "source": s} for s in source)]
    block = {"type": "tool_result", "tool_use_id": "toolu_1", "content": content}
    return {"type": "user", "message": {"role": "user", "content": [block]}}


async def stored_attachments() -> int:
    async with get_sessionmaker()() as db:
        return await db.scalar(select(func.count()).select_from(Attachment)) or 0


async def test_a_large_image_comes_from_the_computer_once(authed, device_side: FakeSend):  # noqa: F811
    _, ws = await _connect(authed, capabilities=CAN, code_engines=["claude"])
    await announce(ws, KEY)
    shot = png(200, noise=True)  # far over what is stored of an event
    await send(ws, (1, read(png(), shot)), key=KEY)
    job = await row()
    before = await stored_attachments()
    device_side.answers["code_image"] = {"data": shot, "mime": "image/png"}
    url = f"/api/code/jobs/{job.id}/events/1/images/1"
    r = await authed.get(url)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content == base64.b64decode(shot)
    action, fields, _ = device_side.sent[-1]
    assert (action, fields) == ("code_image", {"job_id": KEY, "seq": 1, "position": 1})

    # Kept: the computer isn't asked again, also when it is away.
    await ws.disconnect()
    assert (await authed.get(url)).content == r.content
    assert len(device_side.sent) == 1
    assert await stored_attachments() == before + 1

    await service.prune(datetime.now(UTC) + timedelta(days=4000))
    assert await stored_attachments() == before


async def test_a_small_image_is_in_the_event(authed, device_side: FakeSend):  # noqa: F811
    _, ws = await _connect(authed, capabilities=CAN, code_engines=["claude"])
    await announce(ws, KEY)
    await send(ws, (1, read(png())), key=KEY)
    job = await row()
    r = await authed.get(f"/api/code/jobs/{job.id}/events/1/images/0")
    assert r.status_code == 200 and r.content == base64.b64decode(png())
    assert not device_side.sent
    await ws.disconnect()


async def test_what_cant_be_shown(authed, device_side: FakeSend):  # noqa: F811
    _, ws = await _connect(authed, code_engines=["claude"])
    await announce(ws, KEY)
    await send(ws, (1, read(png(200, noise=True))), key=KEY)
    job = await row()
    base = f"/api/code/jobs/{job.id}/events"
    r = await authed.get(f"{base}/1/images/0")
    assert (r.status_code, error_code(r)) == (409, "view_images_unsupported")
    assert (await authed.get(f"{base}/9/images/0")).status_code == 404
    assert (await authed.get(f"{base}/1/images/100")).status_code == 422
    await ws.disconnect()
    r = await authed.get(f"{base}/1/images/0")
    assert (r.status_code, error_code(r)) == (409, "device_offline")

    _, ws = await _connect(authed, "Other", capabilities=CAN, code_engines=["claude"])
    other = "20261124-101500-st09"
    await announce(ws, other)
    await send(ws, (1, read(png(200, noise=True))), key=other)
    device_side.answers["code_image"] = {"data": base64.b64encode(b"<svg/>").decode()}
    r = await authed.get(f"/api/code/jobs/{(await row(other)).id}/events/1/images/0")
    assert (r.status_code, error_code(r)) == (422, "bad_image")
    await ws.disconnect()


def test_the_images_of_an_opencode_call():
    files = [
        {"mime": "application/pdf", "url": "data:application/pdf;base64,AAAA"},
        {"mime": "image/png", "url": f"data:image/png;base64,{png()}"},
        {"mime": "image/png", "url": "https://example.com/a.png"},
    ]
    event = {"type": "tool_use", "part": {"tool": "read", "state": {"attachments": files}}}
    assert inline(event, 0) == base64.b64decode(png())
    assert inline(event, 1) is None and inline(event, 2) is None
    assert inline({"type": "user", "message": "odd"}, 0) is None
