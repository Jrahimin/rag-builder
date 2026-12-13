"""Opt-in project staging activation."""

import sqlalchemy as sa
from alembic import op

revision = "20261213_0043"
down_revision = "20261003_0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column(
            "staging_index_activation", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    op.drop_column("projects", "staging_index_activation")
