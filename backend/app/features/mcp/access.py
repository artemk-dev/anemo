"""Per-request tool allowlist for inbound stateless MCP requests."""

from contextvars import ContextVar
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, Tool

# Cumulative levels. A tool missing from this table is never exposed.
LEVELS = ("read", "create", "edit", "cancel")
TOOLS = {
    "notes": (
        ("list_notes", "read_note", "search_notes"),
        ("create_note",),
        ("update_note", "append_note", "move_note", "set_note_tags"),
    ),
    "tasks": (("list_tasks", "list_task_tags"), ("create_task",), ("update_task",)),
    "memories": (("search_memories",), ("create_memory",), ("update_memory",)),
    "calendar": (
        ("list_events", "check_availability"),
        ("create_event",),
        ("reschedule_event", "categorize_event"),
        ("cancel_event",),
    ),
}
allowed: ContextVar[frozenset[str]] = ContextVar("mcp_tools", default=frozenset())


def grants(permissions: dict[str, str]) -> frozenset[str]:
    names: set[str] = set()
    for category, groups in TOOLS.items():
        level = permissions.get(category, "off")
        if level in LEVELS:
            for group in groups[: LEVELS.index(level) + 1]:
                names.update(group)
    if names.intersection({"list_tasks", "list_notes", "list_events"}):
        names.add("list_projects")
    if names:
        names.add("workspace_context")
    return frozenset(names)


class ScopedServer(MCPServer):
    async def list_tools(self) -> list[Tool]:
        return [tool for tool in await super().list_tools() if tool.name in allowed.get()]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        if name not in allowed.get():
            raise ToolError("Tool unavailable for this key")
        return await super().call_tool(name, arguments, context)
