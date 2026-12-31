"""The images a job looked at (docs/specs/code-sessions.md §18, docs/device-contracts.md
§7.9): a screenshot Claude Code opened with Read, one an MCP tool answered with, a file
OpenCode or Antigravity read.

Their bytes don't survive the trimming of a job's events (§6), but the job's log on its
computer has them. So the first time the page shows image `position` of the event `seq`,
it is taken from the stored event when that is whole, else asked from the computer
(`code_image`, Anemo Desktop 1.14.0), scaled down like a prompt's image and kept as an
attachment, which goes when the job is pruned.

The server only ever names a job, an event and a number: which file or bytes that is, the
job's own log says.
"""

import asyncio
import base64
import binascii
import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFound
from app.features.attachments import service as attachments
from app.features.attachments.images import NotAnImage, PreparedImage, prepare
from app.features.attachments.models import Attachment
from app.features.code_sessions import control, service
from app.features.code_sessions.images import EXTENSIONS
from app.features.code_sessions.models import CodeJobEvent, CodeJobImage

log = logging.getLogger(__name__)

MAX_POSITION = 99
MAX_BYTES = 8 * 1024 * 1024  # what the computer sends at most (device-contracts.md §7.9)
TIMEOUT_S = 30.0


class ViewedImagesUnsupported(control.ImagesUnsupported):
    code = "view_images_unsupported"


class BadViewedImage(AppError):
    status_code = 422
    code = "bad_image"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def inline(event: dict[str, Any], position: int) -> bytes | None:
    """Image `position` of a stored event, when its bytes are all there. Images are counted
    as the page (timeline.ts) and the computer (JobImages.cs) count them: the image blocks
    of a Claude Code event's tool results, or the image attachments of an OpenCode call."""
    found: list[Any] = []
    if event.get("type") == "tool_use":
        for item in _list(_dict(_dict(event.get("part")).get("state")).get("attachments")):
            if str(_dict(item).get("mime") or "").startswith("image/"):
                head, _, rest = str(_dict(item).get("url") or "").partition(",")
                found.append(rest if head.endswith(";base64") else None)
    else:
        for block in _list(_dict(event.get("message")).get("content")):
            if _dict(block).get("type") == "tool_result":
                for part in _list(_dict(block).get("content")):
                    if _dict(part).get("type") == "image":
                        found.append(_dict(_dict(part).get("source")).get("data"))
    data = found[position] if position < len(found) else None
    return _decode(data)


def _decode(data: Any) -> bytes | None:
    if not isinstance(data, str) or not data:
        return None
    try:
        return base64.b64decode(data, validate=True)  # a trimmed string has "…" in it
    except (binascii.Error, ValueError):
        return None


async def _kept(db: AsyncSession, job_id: uuid.UUID, seq: int, position: int) -> Attachment | None:
    return await db.scalar(
        select(Attachment)
        .join(CodeJobImage, CodeJobImage.attachment_id == Attachment.id)
        .where(
            CodeJobImage.job_id == job_id,
            CodeJobImage.seq == seq,
            CodeJobImage.position == position,
        )
    )


async def _from_computer(
    db: AsyncSession, device_id: uuid.UUID, job_key: str, seq: int, position: int
) -> bytes:
    device, offer = await control.checked_computer(db, device_id, need="share")
    if "code.view_images" not in offer.capabilities:
        raise ViewedImagesUnsupported(
            f"Anemo Desktop on “{device.name}” can't show the images a job looked at yet: "
            "update it to 1.14.0 or later."
        )
    await db.close()  # nothing is held while the computer answers
    state = await control.send_command(
        device, "code_image", {"job_id": job_key, "seq": seq, "position": position}, TIMEOUT_S
    )
    data = _decode(state.get("data"))
    if data is None or len(data) > MAX_BYTES:
        raise BadViewedImage(f"“{device.name}” sent an image that can't be read.")
    return data


async def _prepared(data: bytes) -> PreparedImage | None:
    try:
        return await asyncio.to_thread(prepare, data)
    except NotAnImage:
        return None


async def get(db: AsyncSession, job_id: uuid.UUID, seq: int, position: int) -> Attachment:
    """Image `position` of the job's event `seq`: the kept copy, or a new one. Commits."""
    kept = await _kept(db, job_id, seq, position)
    if kept is not None:
        return kept
    job = await service.get(db, job_id)
    device_id, job_key = job.device_id, job.job_key
    event = await db.scalar(
        select(CodeJobEvent.event).where(CodeJobEvent.job_id == job_id, CodeJobEvent.seq == seq)
    )
    if event is None:
        raise NotFound("The job has no such event")
    whole = inline(event, position)
    image = await _prepared(whole) if whole is not None else None
    if image is None:
        data = await _from_computer(db, device_id, job_key, seq, position)
        image = await _prepared(data)
    if image is None:
        raise BadViewedImage("This image can't be read.")
    name = f"job-image-{seq}-{position}.{EXTENSIONS[image.mime]}"
    att = await attachments.store_image(db, name, image, None)
    db.add(CodeJobImage(job_id=job_id, seq=seq, position=position, attachment_id=att.id))
    path = attachments.file_path(att)
    try:
        await db.commit()
    except IntegrityError:
        # Asked for twice at once (the other one kept it), or the job was pruned meanwhile.
        await db.rollback()
        await asyncio.to_thread(path.unlink, True)
        kept = await _kept(db, job_id, seq, position)
        if kept is None:
            raise NotFound("The job is gone") from None
        return kept
    return att
