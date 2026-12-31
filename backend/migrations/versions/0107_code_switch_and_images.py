"""Code page: jobs that took a thread over from another engine, and the images a job looked at.

Revision ID: 0107
Revises: 0106
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("code_jobs", sa.Column("switched_from", sa.String(20)))
    op.create_table(
        "code_job_images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("attachment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["code_jobs.id"],
            name="fk_code_job_images_job_id_code_jobs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["attachment_id"],
            ["attachments.id"],
            name="fk_code_job_images_attachment_id_attachments",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_code_job_images"),
        sa.UniqueConstraint(
            "job_id", "seq", "position", name="uq_code_job_images_job_id_seq_position"
        ),
    )
    op.create_index("ix_code_job_images_attachment_id", "code_job_images", ["attachment_id"])


def downgrade() -> None:
    op.drop_table("code_job_images")
    op.drop_column("code_jobs", "switched_from")
