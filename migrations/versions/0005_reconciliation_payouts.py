"""reconciliation, settlement flags, payouts, job runs"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE payment_intents ADD COLUMN reconciled_at timestamptz")
    op.execute("ALTER TABLE payment_intents ADD COLUMN settled_at timestamptz")
    op.execute("""
    CREATE TABLE payouts (
        id          text PRIMARY KEY,
        merchant_id text NOT NULL REFERENCES merchants(id),
        livemode    boolean NOT NULL,
        amount      bigint NOT NULL CHECK (amount > 0),
        currency    text NOT NULL DEFAULT 'XOF' CHECK (currency = 'XOF'),
        status      text NOT NULL DEFAULT 'paid',
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("""
    CREATE TABLE reconciliations (
        day     date PRIMARY KEY,
        status  text NOT NULL,
        summary jsonb NOT NULL,
        ran_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("""
    CREATE TABLE reconciliation_discrepancies (
        id               bigserial PRIMARY KEY,
        day              date NOT NULL,
        operator         text NOT NULL,
        kind             text NOT NULL CHECK (kind IN (
            'missing_in_ledger','missing_in_statement','amount_mismatch','duplicate')),
        operator_ref     text,
        intent_id        text,
        ledger_amount    bigint,
        statement_amount bigint,
        detail           text NOT NULL,
        created_at       timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("CREATE INDEX ix_discrepancies_day ON reconciliation_discrepancies (day)")
    op.execute("""
    CREATE TABLE job_runs (
        name     text NOT NULL,
        run_date date NOT NULL,
        ran_at   timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (name, run_date)
    )
    """)


def downgrade() -> None:
    for t in ("job_runs", "reconciliation_discrepancies", "reconciliations", "payouts"):
        op.execute(f"DROP TABLE {t}")
    op.execute("ALTER TABLE payment_intents DROP COLUMN settled_at")
    op.execute("ALTER TABLE payment_intents DROP COLUMN reconciled_at")
