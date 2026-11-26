"""operator callbacks and reconciliation alerts"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE operator_callbacks (
        id           bigserial PRIMARY KEY,
        operator     text NOT NULL,
        operator_ref text NOT NULL,
        intent_id    text REFERENCES payment_intents(id),
        status       text NOT NULL,
        payload      jsonb NOT NULL,
        received_at  timestamptz NOT NULL DEFAULT now(),
        UNIQUE (operator, operator_ref)
    )
    """)
    op.execute("""
    CREATE TABLE reconciliation_alerts (
        id         bigserial PRIMARY KEY,
        intent_id  text REFERENCES payment_intents(id),
        operator   text NOT NULL,
        kind       text NOT NULL,
        detail     text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE reconciliation_alerts")
    op.execute("DROP TABLE operator_callbacks")
