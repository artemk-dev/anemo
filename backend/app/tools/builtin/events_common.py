"""Shared calendar tool formatting and argument resolution."""

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.features.calendar import recurrence, service
from app.features.projects import service as projects
from app.features.settings import service as settings_service
from app.tools.builtin import linking
from app.tools.builtin import sources as src


async def user_tz(db: Any) -> str:
    return await settings_service.user_timezone(db)  # UTC if the setting isn't a valid zone


def instant(value: datetime, tz: str) -> datetime:
    """Naive times are local times of the user."""
    return value if value.tzinfo else value.replace(tzinfo=recurrence.zone(tz))


def describe(occ: service.Occurrence, tz: str) -> str:
    zone = recurrence.zone(tz)
    start, end = occ.start_at.astimezone(zone), occ.end_at.astimezone(zone)
    if occ.event.all_day:
        last = (end - timedelta(seconds=1)).date()
        when = (
            f"{start:%Y-%m-%d} (all day)" if last == start.date() else f"{start:%Y-%m-%d} to {last}"
        )
    elif start.date() == end.date():
        when = f"{start:%Y-%m-%d %H:%M}-{end:%H:%M}"
    else:
        when = f"{start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}"
    extras = []
    if occ.location:
        extras.append(f"at {occ.location}")
    if occ.event.rrule:
        extras.append(
            f"repeats: {occ.event.rrule}; this occurrence: {occ.original_start.isoformat()}"
        )
    if props := linking.values_text(occ.event.properties):
        extras.append(props)
    extras += src.facts(occ.event)
    tail = f" ({'; '.join(extras)})" if extras else ""
    return f"[{occ.event.id}] {when}  {occ.title}{tail}"


def parse_id(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


async def project_id_for(
    db: AsyncSession, name: str | None, default: uuid.UUID | None
) -> uuid.UUID | None:
    """Calendar access can file events under existing projects, never create projects."""
    if name is None:
        return default
    if not name.strip():
        return None
    project = await projects.find(db, name)
    if project is None:
        raise AppError("Unknown project. Use list_projects to choose an existing project.")
    return project.id
