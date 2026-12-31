"""Which thread a job belongs to (docs/specs/code-sessions.md D8): a job that resumes the
session of another job of its computer is in that job's thread. Part of the change ingest.py
is making: nothing here commits."""

import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.code_sessions.models import CodeJob


async def join_parent(db: AsyncSession, job: CodeJob) -> bool:
    """A job that starts its own thread and resumes a session another job of its
    device had joins that job's thread (its own followers with it)."""
    if job.thread_id != job.id or not job.resume_session:
        return False
    parent = await db.scalar(
        select(CodeJob)
        .where(
            CodeJob.device_id == job.device_id,
            CodeJob.session_id == job.resume_session,
            CodeJob.id != job.id,
            CodeJob.thread_id != job.id,
        )
        .order_by(CodeJob.started_at, CodeJob.id)
        .limit(1)
    )
    if parent is None:
        return False
    await move_threads(db, [job.id], parent.thread_id)
    job.thread_id = parent.thread_id
    return True


async def join(db: AsyncSession, job: CodeJob, thread_id: uuid.UUID | None) -> bool:
    """Put a job that starts its own thread into `thread_id` (with its followers): one that
    took the thread over with another engine resumes no session that says so (§17)."""
    if thread_id is None or job.thread_id != job.id or thread_id == job.id:
        return False
    await move_threads(db, [job.id], thread_id)
    job.thread_id = thread_id
    return True


async def adopt_followers(db: AsyncSession, job: CodeJob) -> bool:
    """The job's session id is known now: jobs of its device that resume it and start
    their own thread move into the job's thread (with their own followers)."""
    if not job.session_id:
        return False
    roots = list(
        await db.scalars(
            select(CodeJob.id).where(
                CodeJob.device_id == job.device_id,
                CodeJob.resume_session == job.session_id,
                CodeJob.id != job.id,
                CodeJob.thread_id == CodeJob.id,
                CodeJob.id != job.thread_id,  # never a circle
            )
        )
    )
    if not roots:
        return False
    await move_threads(db, roots, job.thread_id)
    return True


async def move_threads(db: AsyncSession, roots: list[uuid.UUID], into: uuid.UUID) -> None:
    await db.execute(
        update(CodeJob)
        .where(CodeJob.thread_id.in_(roots))
        .values(thread_id=into)
        .execution_options(synchronize_session="fetch")
    )
