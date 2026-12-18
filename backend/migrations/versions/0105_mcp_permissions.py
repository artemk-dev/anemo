"""Limit legacy MCP keys to their original categories."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0105"
down_revision = "0104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_tokens", sa.Column("mcp_permissions", JSONB(), nullable=True))
    tokens = sa.table(
        "api_tokens", sa.column("prefix", sa.String), sa.column("mcp_permissions", JSONB)
    )
    op.execute(
        tokens.update()
        .where(tokens.c.prefix.startswith("mcp_", autoescape=True))
        .values(mcp_permissions={"notes": "edit", "tasks": "edit"})
    )


def downgrade() -> None:
    # An older server would grant *every* MCP key write access to notes and tasks.
    tokens = sa.table("api_tokens", sa.column("prefix", sa.String))
    keys = sa.select(tokens.c.prefix).where(tokens.c.prefix.startswith("mcp_", autoescape=True))
    if op.get_bind().scalar(keys.limit(1)) is not None:
        raise RuntimeError("Revoke MCP keys before downgrading to a server without access levels")
    op.drop_column("api_tokens", "mcp_permissions")
