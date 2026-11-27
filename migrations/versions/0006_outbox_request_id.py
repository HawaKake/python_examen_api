"""request_id on outbox events (propagated to the worker)"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE outbox_events ADD COLUMN request_id text")


def downgrade() -> None:
    op.execute("ALTER TABLE outbox_events DROP COLUMN request_id")
