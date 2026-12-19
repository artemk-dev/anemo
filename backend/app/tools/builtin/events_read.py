"""Calendar tools for listing and reading events."""

from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.core.errors import AppError
from app.core.refs import ObjectRef, ref_url
from app.features.calendar import recurrence, service
from app.features.calendar.models import CalendarEvent
from app.features.provenance import service as provenance
from app.features.tasks.models import Project, Task
from app.features.trash.models import TrashedItem
from app.tools.base import Tool, ToolContext, ToolResult
from app.tools.builtin import linking
from app.tools.builtin import sources as src
from app.tools.builtin.events_common import describe, parse_id, project_id_for, user_tz

# list_events without a range of days lists at most this many events.
FIND_LIMIT = 200


class ListEventsInput(BaseModel):
    project: str | None = Field(
        None, min_length=1, max_length=100, description="Existing project name"
    )
    start: date | None = Field(None, description="First day (optional with a filter)")
    end: date | None = Field(None, description="Last day (default: 7 days after start)")
    source: str | None = Field(None, max_length=40, description=src.LIST_SOURCE)
    external_key: str | None = Field(None, max_length=200, description=src.LIST_EXTERNAL_KEY)
    query: str | None = Field(
        None, max_length=200, description="Words in the title, notes or location"
    )
    properties: dict[str, Any] | None = Field(
        None, max_length=30, description=linking.PROPERTY_FILTER
    )


class ListEvents(Tool):
    name = "list_events"
    description = (
        "List the user's calendar events in a range of days (repeating events included). "
        "With project, source, external_key, query or properties the range is optional. "
        "Use get_event to see one event in full."
    )
    capability = "calendar.read"
    Input = ListEventsInput

    async def run(self, args: ListEventsInput, ctx: ToolContext) -> ToolResult:
        filtered = bool(args.properties or (args.project or "").strip()) or any(
            v and v.strip() for v in (args.source, args.external_key, args.query)
        )
        if args.start is None and not filtered:
            return ToolResult(
                content="Give a start day or filter by project, source, external_key or query.",
                is_error=True,
            )
        async with get_sessionmaker()() as db:
            tz = await user_tz(db)
            try:
                project_id = await project_id_for(db, args.project, None)
            except AppError as exc:
                return ToolResult(content=exc.message, is_error=True)
            cut = False
            if args.start is None:
                try:
                    events = await service.find_events(
                        db,
                        project_id=project_id,
                        source=args.source,
                        external_key=args.external_key,
                        query=args.query,
                        property_filter=args.properties,
                        limit=FIND_LIMIT + 1,
                    )
                except AppError as exc:
                    return ToolResult(content=exc.message, is_error=True)
                cut = len(events) > FIND_LIMIT
                found = [service.base_occurrence(e, e.start_at) for e in events[:FIND_LIMIT]]
                span = ""
            else:
                last = args.end or args.start + timedelta(days=7)
                span = f" from {args.start} to {last}"
                try:
                    found = await service.occurrences(
                        db,
                        recurrence.local_midnight(args.start, tz),
                        recurrence.local_midnight(last + timedelta(days=1), tz),
                        project_id=project_id,
                        source=args.source,
                        external_key=args.external_key,
                        query=args.query,
                        property_filter=args.properties,
                    )
                except AppError as exc:
                    return ToolResult(content=exc.message, is_error=True)
            trashed = (
                await src.in_trash(db, "event", args.external_key.strip())
                if not found and args.external_key
                else ""
            )
        if not found:
            return ToolResult(content=f"No events{' match' if filtered else ''}{span}.{trashed}")
        head = f"Times are in {tz}."
        if args.start is None:
            head += " Matching events, the latest first (a repeating one as its first):"
        text = head + "\n" + "\n".join(describe(o, tz) for o in found)
        if cut:
            text += (
                f"\nThe list was cut at the latest {FIND_LIMIT}. To see the others, narrow it: "
                "give a range of days (start, end), a source, an external_key or more words."
            )
        return ToolResult(content=text)


class GetEventInput(BaseModel):
    id: str = Field(description="The event's id (from list_events)")


class GetEvent(Tool):
    name = "get_event"
    description = (
        "One event in full: its notes, reminder, project and task, its properties, its "
        "links and what links to it, where a synced event came from (source, external_key, "
        "link, last sync, whether the user changed it by hand) and who created and last "
        "changed it."
    )
    capability = "calendar.read"
    Input = GetEventInput

    async def run(self, args: GetEventInput, ctx: ToolContext) -> ToolResult:
        event_id = parse_id(args.id)
        async with get_sessionmaker()() as db:
            event = await db.get(CalendarEvent, event_id) if event_id else None
            if event is None:
                trashed = (
                    await db.scalar(
                        select(TrashedItem)
                        .where(TrashedItem.kind == "event", TrashedItem.item_id == event_id)
                        .order_by(TrashedItem.deleted_at.desc())
                        .limit(1)
                    )
                    if event_id
                    else None
                )
                if trashed is not None and "event" in trashed.payload:
                    return ToolResult(
                        content=f"The event “{trashed.title}” was moved to the trash on "
                        f"{trashed.deleted_at:%Y-%m-%d}; only the user can restore it "
                        "(Calendar > Trash).",
                        is_error=True,
                    )
                return ToolResult(content=f"No event with id {args.id}.", is_error=True)
            tz = await user_tz(db)
            lines = [describe(service.base_occurrence(event, event.start_at), tz)]
            notes = event.description.strip() or "(none)"
            lines.append("Notes:\n" + await provenance.plugin_text(db, event.updated_by_ref, notes))
            facts = [f"Times are in {tz}", f"reference {ref_url('event', event.id)}"]
            if event.remind_minutes is not None:
                facts.append(f"reminder {event.remind_minutes} minutes before")
            project = await db.get(Project, event.project_id) if event.project_id else None
            if project is not None:
                facts.append(f"project {project.name}")
            task = await db.get(Task, event.task_id) if event.task_id else None
            if task is not None:
                facts.append(f"for the task [{task.id}] {task.title}")
            if props := linking.values_text(event.properties):
                facts.append(f"properties: {props}")
            lines.append("; ".join(facts) + ".")
            if linked := await linking.links_text(db, ObjectRef("event", event.id), ctx):
                lines.append(linked)
            if details := src.details(event):
                lines.append(details)
            if made := await provenance.summary(db, event.created_by_ref, event.updated_by_ref):
                lines.append(made)
        return ToolResult(content="\n\n".join(lines))
