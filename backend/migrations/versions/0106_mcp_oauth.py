"""Confidential OAuth clients for inbound MCP. One active grant per client."""

import sqlalchemy as sa
from alembic import op

revision = "0106"
down_revision = "0105"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_tokens", sa.Column("oauth_redirect_uri", sa.String(2048)))
    op.add_column("api_tokens", sa.Column("access_hash", sa.String(64)))
    op.add_column("api_tokens", sa.Column("access_expires", sa.DateTime(timezone=True)))
    op.add_column("api_tokens", sa.Column("refresh_hash", sa.String(64)))
    op.add_column("api_tokens", sa.Column("refresh_expires", sa.DateTime(timezone=True)))
    op.create_index("ix_api_tokens_access_hash", "api_tokens", ["access_hash"], unique=True)


def downgrade() -> None:
    tokens = sa.table("api_tokens", sa.column("oauth_redirect_uri", sa.String))
    if (
        op.get_bind().scalar(
            sa.select(tokens.c.oauth_redirect_uri)
            .where(tokens.c.oauth_redirect_uri.is_not(None))
            .limit(1)
        )
        is not None
    ):
        raise RuntimeError("Revoke MCP OAuth clients before downgrading")
    op.drop_index("ix_api_tokens_access_hash", table_name="api_tokens")
    for name in (
        "refresh_expires",
        "refresh_hash",
        "access_expires",
        "access_hash",
        "oauth_redirect_uri",
    ):
        op.drop_column("api_tokens", name)
