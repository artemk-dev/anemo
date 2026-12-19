"""Project metadata and folder placement for external workspace tools."""

from typing import Annotated, Any
from uuid import UUID

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.projects import service
from app.features.tasks.models import Project

ProjectId = Annotated[UUID, Field(description="Existing project ID from list_projects")]
Tags = Annotated[list[str], Field(max_length=20, description="Tag names, separate from project_id")]


async def directory(db: AsyncSession, include_archived: bool) -> list[dict[str, Any]]:
    # Avoid instructions, conversation counts and side effects of the UI project listing.
    stmt = select(Project.id, Project.name, Project.archived).order_by(
        Project.archived, Project.name
    )
    if not include_archived:
        stmt = stmt.where(Project.archived.is_(False))
    return [
        {"id": str(pid), "name": name, "archived": archived}
        for pid, name, archived in await db.execute(stmt)
    ]


async def folders(db: AsyncSession) -> dict[str, str]:
    return {slug: str(pid) for slug, pid in await db.execute(select(Project.slug, Project.id))}


async def destination(db: AsyncSession, project_id: UUID | None, folder: str) -> str:
    if project_id is None:
        return folder
    project = await service.get(db, project_id)
    if ".." in folder.replace("\\", "/").split("/"):
        raise ToolError("Choose a folder inside the project")
    return "/".join(part for part in (project.slug, folder.strip("/")) if part)


def assignment(project_id: UUID | None, clear_project: bool) -> dict[str, UUID | None]:
    if clear_project and project_id is not None:
        raise ToolError("Choose project_id or clear_project, not both")
    return {"project_id": project_id} if clear_project or project_id is not None else {}
