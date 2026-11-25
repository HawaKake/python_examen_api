"""ledger"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE ledger_transactions (
        id          text PRIMARY KEY,
        description text NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("""
    CREATE TABLE ledger_entries (
        id             bigserial PRIMARY KEY,
        transaction_id text NOT NULL REFERENCES ledger_transactions(id),
        account        text NOT NULL,
        amount         bigint NOT NULL CHECK (amount <> 0),
        created_at     timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("CREATE INDEX ix_entries_account ON ledger_entries(account)")
    op.execute("CREATE INDEX ix_entries_tx ON ledger_entries(transaction_id)")

    # 1) Immutabilité : ni UPDATE ni DELETE (XG-16)
    op.execute("""
    CREATE FUNCTION ledger_forbid_change() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'ledger is immutable';
    END;
    $$ LANGUAGE plpgsql
    """)
    op.execute("""
    CREATE TRIGGER trg_entries_immutable
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change()
    """)
    op.execute("""
    CREATE TRIGGER trg_tx_immutable
    BEFORE UPDATE OR DELETE ON ledger_transactions
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change()
    """)

    # 2) Équilibre : vérifié au COMMIT (contrainte différée)
    op.execute("""
    CREATE FUNCTION ledger_check_balanced() RETURNS trigger AS $$
    DECLARE s bigint;
    BEGIN
        SELECT COALESCE(SUM(amount), 0) INTO s
        FROM ledger_entries WHERE transaction_id = NEW.transaction_id;
        IF s <> 0 THEN
            RAISE EXCEPTION 'unbalanced ledger transaction %', NEW.transaction_id
                USING ERRCODE = '23514';
        END IF;
        RETURN NULL;
    END;
    $$ LANGUAGE plpgsql
    """)
    op.execute("""
    CREATE CONSTRAINT TRIGGER trg_entries_balanced
    AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_check_balanced()
    """)


def downgrade() -> None:
    op.execute("DROP TABLE ledger_entries")
    op.execute("DROP TABLE ledger_transactions")
    op.execute("DROP FUNCTION ledger_check_balanced()")
    op.execute("DROP FUNCTION ledger_forbid_change()")
