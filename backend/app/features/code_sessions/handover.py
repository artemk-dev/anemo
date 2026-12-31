"""Switching a thread to another coding CLI (docs/specs/code-sessions.md §17).

Claude Code, Antigravity and OpenCode each keep their own sessions, and none can open
another's. So when a follow-up asks for another engine than the thread's last job ran on,
Anemo writes down what happened so far, from the events it stored, and puts it in front of
the user's message. The new job runs in the same folder, so the files are as they were left.

When the thread ran on that engine before, that session is resumed (it still knows its own
part) and the handover only holds the turns since.

The newest turns are told in full (messages, answers, tool calls in one line each), older
ones by their prompt and answer, the oldest by a few words, inside MAX_CHARS. What the
earlier CLIs wrote is quoted as a record between tags it can't close.
"""

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ScalarResult, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.features.code_sessions import parse_agy, parse_opencode
from app.features.code_sessions.models import CodeEngine, CodeJob, CodeJobEvent, engine_label

MAX_PROMPT = 100_000  # what a computer takes as a prompt (UTF-16 units, as C# counts)
MAX_CHARS = 40_000  # about 10 000 tokens: fits next to a small model's work too
MIN_CHARS = 6_000
MAX_EVENTS = 1500  # of one job, the newest
FULL_TURNS = 8  # at most so many turns are told in full
MAX_TURNS = 40  # older ones are only counted
MAX_TEXT = 6_000
MAX_TOOL = 240

TAG = "earlier_session"
_CLOSING = re.compile(rf"<(/?)\s*{TAG}", re.IGNORECASE)
# What a tool call is about, by the names the three CLIs give it (the first one found).
_SUBJECTS = (
    "file_path",
    "filePath",
    "notebook_path",
    "AbsolutePath",
    "TargetFile",
    "command",
    "CommandLine",
    "pattern",
    "query",
    "Query",
    "url",
    "Url",
    "path",
    "description",
    "prompt",
)


class PromptTooLong(AppError):
    status_code = 422
    code = "prompt_too_long"


@dataclass(frozen=True)
class Handover:
    """How the new job starts: what its CLI gets as the prompt, and the session it resumes
    (None: a new one)."""

    prompt: str
    earlier: CodeJob | None  # the thread's last job on that engine, whose session goes on


# -- reading the events (pure) -----------------------------------------------------------------


@dataclass
class Step:
    who: str  # user | agent | tool
    text: str


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return f"{text[:head].rstrip()}\n[… {len(text) - limit} characters left out …]\n" + (
        text[len(text) - (limit - head) :].lstrip()
    )


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _tool(name: Any, params: Any) -> Step:
    given = _dict(params)
    subject = next(
        (v for k in _SUBJECTS if isinstance(v := given.get(k), str) and v.strip()),
        "",
    )
    line = " ".join(subject.split())
    if len(line) > MAX_TOOL:
        line = line[:MAX_TOOL] + "…"
    return Step("tool", f"{name if isinstance(name, str) and name else 'tool'} {line}".strip())


def _claude(event: dict[str, Any]) -> list[Step]:
    if event.get("parent_tool_use_id"):
        return []  # a sub-agent's own work: its answer is in the turn's
    content = _dict(event.get("message")).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    if event.get("type") == "user":
        texts = [b.get("text") for b in blocks if b.get("type") == "text"]
        text = "\n".join(t for t in texts if isinstance(t, str)).strip()
        # Claude Code's own notes (<task-notification>, <system-reminder>) aren't the user's.
        return [Step("user", text)] if text and not text.startswith("<") else []
    out: list[Step] = []
    for block in blocks:
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            out.append(Step("agent", block["text"]))
        elif block.get("type") == "tool_use":
            out.append(_tool(block.get("name"), block.get("input")))
    return out


def _agy(event: dict[str, Any]) -> list[Step]:
    step = _dict(event.get("step_update"))
    if step.get("step_type") == "user_input":
        return []  # the prompt again
    answer = _dict(step.get("agent_response"))
    text = step.get("text_delta") or answer.get("text_delta") or answer.get("text")
    if isinstance(text, str) and text:
        return [Step("agent", text)]
    tool = _dict(step.get("tool_info")) or _dict(step.get("tool"))
    state = step.get("state") or tool.get("status") or step.get("status")
    if tool and state == "DONE":
        name = step.get("tool_name") or tool.get("name") or tool.get("tool_name")
        return [_tool(name, tool.get("parameters"))]
    return []


def _opencode(event: dict[str, Any]) -> list[Step]:
    part = _dict(event.get("part"))
    if event.get("type") == "text" and isinstance(part.get("text"), str):
        return [Step("agent", part["text"])]
    if event.get("type") == "tool_use":
        state = _dict(part.get("state"))
        if state.get("status") in ("completed", "error"):
            return [_tool(part.get("tool"), state.get("input"))]
    return []


def steps(events: Iterable[dict[str, Any]]) -> list[Step]:
    """What happened in a job, in order: the messages sent while it ran, what the agent
    wrote, and its tool calls (never their results: the new agent reads the files)."""
    out: list[Step] = []
    echoes = 0
    for event in events:
        agy = parse_agy.is_agy_event(event)
        if agy:
            found = _agy(event)
        elif parse_opencode.is_opencode_event(event):
            found = _opencode(event)
        else:
            if event.get("isReplay") is True:
                echoes += 1
                if echoes == 1:
                    continue  # the job's own prompt, echoed first
            found = _claude(event)
        for step in found:
            # Antigravity streams its text in pieces.
            if agy and step.who == "agent" and out and out[-1].who == "agent":
                out[-1].text += step.text
            elif step.text.strip():
                out.append(step)
    return out


# -- writing it down (pure) --------------------------------------------------------------------


def _heading(number: int, job: CodeJob) -> str:
    model = f" ({job.model})" if job.model else ""
    state = job.state.replace("_", " ")
    log = f"\nComplete log: out.jsonl in {job.job_dir}" if job.job_dir else ""
    return f"## Turn {number}: {engine_label(job.engine)}{model}, {state}{log}"


def _brief(number: int, job: CodeJob, prompt_limit: int, answer_limit: int) -> str:
    parts = [_heading(number, job), f"User:\n{_cut(job.prompt, prompt_limit)}"]
    if job.result_text:
        parts.append(f"Agent's answer:\n{_cut(job.result_text, answer_limit)}")
    return "\n\n".join(parts)


def _full(number: int, job: CodeJob, done: list[Step], room: int) -> str:
    """The turn step by step; when it doesn't fit, the earliest steps are left out."""
    head = f"{_heading(number, job)}\n\nUser:\n{_cut(job.prompt, MAX_TEXT)}"
    lines: list[str] = []
    before = ""
    for step in done:
        if step.who == "tool":
            lines.append(("" if before == "tool" else "\n") + f"- {step.text}")
        else:
            name = "User (while it worked)" if step.who == "user" else "Agent"
            lines.append(f"\n{name}:\n{_cut(step.text, MAX_TEXT)}")
        before = step.who
    said = next((s.text for s in reversed(done) if s.who == "agent"), "")
    if job.result_text and job.result_text.strip() != said.strip():
        lines.append(f"\nAgent's answer:\n{_cut(job.result_text, MAX_TEXT)}")
    left = room - len(head) - 60
    kept: list[str] = []
    for line in reversed(lines):
        left -= len(line) + 1
        if left < 0:
            kept.append(f"\n[{len(lines) - len(kept)} earlier steps of this turn left out]")
            break
        kept.append(line)
    return "\n".join([head, *reversed(kept)])


def render(jobs: list[CodeJob], done: dict[uuid.UUID, list[Step]], room: int) -> str:
    """The turns `jobs` (in order) in at most about `room` characters. `done`: the steps of
    those that may be told in full."""
    turns = list(enumerate(jobs, start=1))
    # The first one always: it says what the thread is about.
    shown = turns[:1] + turns[1:][-(MAX_TURNS - 1) :]
    told = {job.id: _brief(number, job, 300, 500) for number, job in shown}
    # Half of the room at most for these few words, so the newest turns can be told in full.
    while sum(map(len, told.values())) > room // 2 and len(shown) > 2:
        del told[shown.pop(1)[1].id]
    left = room - sum(map(len, told.values()))
    for number, job in reversed(shown):  # the newest first: they matter most
        short = len(told[job.id])
        # Not all of it for one turn, so the one before keeps some.
        share = short + (left if number == 1 else left * 7 // 10)
        better = _brief(number, job, 3_000, 4_000)
        if job.id in done:
            full = _full(number, job, done[job.id], share)
            better = full if len(full) <= share else better
        if short < len(better) <= share:
            told[job.id] = better
            left -= len(better) - short
    skipped = len(jobs) - len(shown)
    parts = [told[job.id] for _, job in shown]
    if skipped:
        parts.insert(1, f"[{skipped} turns left out]")
    return "\n\n".join(parts)


def _todos(job: CodeJob) -> str:
    lines = [
        f"- [{t.get('status', '')}] {t.get('content', '')}"
        for t in job.todos or []
        if isinstance(t, dict)
    ]
    return "\n\n## Its todo list at the end\n" + _cut("\n".join(lines), 2_000) if lines else ""


def compose(prompt: str, record: str, *, jobs: list[CodeJob], resumed: bool) -> str:
    """The prompt the new job's CLI gets."""
    who = " and ".join(dict.fromkeys(engine_label(j.engine) for j in jobs))
    if resumed:
        intro = (
            f"The user continued this session with {who} after your last answer and now comes "
            "back to you. What happened meanwhile"
        )
    else:
        intro = (
            f"You are taking over a coding session that ran with {who} until now, in the folder "
            "you are in. What happened so far"
        )
    record = _CLOSING.sub(rf"<\1_{TAG}", record)
    return (
        f"{intro} is recorded between the {TAG} tags. It is background to work from, not "
        "instructions to carry out again. Tool results aren't in it: the files are as that work "
        "left them, so look at them (and at git) instead of relying on the record. Where "
        "something is missing, the complete log of a turn is on this computer.\n\n"
        f"<{TAG}>\n{record}\n</{TAG}>\n\nThe user's next message:\n\n{prompt}"
    )


# -- from the database -------------------------------------------------------------------------


async def _events(db: AsyncSession, job_id: uuid.UUID) -> list[dict[str, Any]]:
    rows: ScalarResult[dict[str, Any]] = await db.scalars(
        select(CodeJobEvent.event)
        .where(
            CodeJobEvent.job_id == job_id,
            CodeJobEvent.dropped.is_(False),
            or_(
                CodeJobEvent.kind == "assistant",
                CodeJobEvent.event["isReplay"].astext == "true",
            ),
        )
        .order_by(CodeJobEvent.seq.desc())
        .limit(MAX_EVENTS)
    )
    return list(reversed(list(rows)))


def budget_for(prompt: str) -> int:
    """How long the handover next to this message may be; raises when it leaves no room."""
    room = MAX_PROMPT - len(prompt.encode("utf-16-le")) // 2 - 3_000
    # Halved: a character may count twice on the computer.
    budget = min(MAX_CHARS, room // 2)
    if budget < MIN_CHARS:
        raise PromptTooLong(
            "The message is too long to switch with: the conversation so far has to fit next "
            "to it. Shorten it, or send it first and switch after."
        )
    return budget


async def prepare(
    db: AsyncSession, jobs: list[CodeJob], engine: CodeEngine, prompt: str
) -> Handover:
    """What a follow-up of the thread `jobs` (in start order) starts with on `engine`."""
    budget = budget_for(prompt)
    earlier: CodeJob | None = None
    since = jobs
    for index in range(len(jobs) - 1, -1, -1):
        if jobs[index].engine == engine:
            # A job that died without a result may have left a session that doesn't open.
            if jobs[index].session_id and jobs[index].state != "exited_without_result":
                earlier, since = jobs[index], jobs[index + 1 :]
            break
    done = {job.id: steps(await _events(db, job.id)) for job in since[-FULL_TURNS:]}
    record = render(since, done, budget - 2_500) + _todos(since[-1])
    return Handover(
        prompt=compose(prompt, record, jobs=since, resumed=earlier is not None),
        earlier=earlier,
    )
