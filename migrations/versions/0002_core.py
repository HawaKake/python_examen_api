"""merchants, api keys, payment intents, events, idempotency"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE merchants (
        id         text PRIMARY KEY,
        name       text NOT NULL,
        email      text NOT NULL UNIQUE,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("""
    CREATE TABLE merchant_environments (
        id             text PRIMARY KEY,
        merchant_id    text NOT NULL REFERENCES merchants(id),
        livemode       boolean NOT NULL,
        public_key     text NOT NULL UNIQUE,
        signing_secret text NOT NULL,
        created_at     timestamptz NOT NULL DEFAULT now(),
        UNIQUE (merchant_id, livemode)
    )
    """)
    op.execute("""
    CREATE TABLE api_keys (
        id             text PRIMARY KEY,
        environment_id text NOT NULL REFERENCES merchant_environments(id),
        secret_hash    text NOT NULL UNIQUE,
        created_at     timestamptz NOT NULL DEFAULT now(),
        expires_at     timestamptz
    )
    """)
    op.execute("""
    CREATE TABLE payment_intents (
        id              text PRIMARY KEY,
        merchant_id     text NOT NULL REFERENCES merchants(id),
        livemode        boolean NOT NULL,
        amount          bigint NOT NULL CHECK (amount BETWEEN 100 AND 2000000),
        currency        text NOT NULL CHECK (currency = 'XOF'),
        fee             bigint NOT NULL CHECK (fee BETWEEN 100 AND 5000),
        net             bigint NOT NULL CHECK (net >= 0 AND net = amount - fee),
        status          text NOT NULL CHECK (status IN (
            'created','processing','succeeded','failed','canceled','expired',
            'partially_refunded','refunded')),
        payer_phone     text NOT NULL CHECK (payer_phone ~ '^\\+2217[0-9]{8}$'),
        operator        text,
        operator_ref    text,
        amount_refunded bigint NOT NULL DEFAULT 0
            CHECK (amount_refunded >= 0 AND amount_refunded <= amount),
        metadata        jsonb NOT NULL DEFAULT '{}',
        created_at      timestamptz NOT NULL DEFAULT now(),
        updated_at      timestamptz NOT NULL DEFAULT now(),
        expires_at      timestamptz NOT NULL,
        succeeded_at    timestamptz,
        version         integer NOT NULL DEFAULT 0
    )
    """)
    op.execute("CREATE INDEX ix_intents_list ON payment_intents (merchant_id, livemode, id DESC)")
    op.execute("CREATE INDEX ix_intents_expiry ON payment_intents (status, expires_at)")
    op.execute("CREATE INDEX ix_intents_payer ON payment_intents (payer_phone, status)")
    op.execute(
        "CREATE UNIQUE INDEX uq_intents_operator_ref ON payment_intents (operator, operator_ref) "
        "WHERE operator_ref IS NOT NULL"
    )
    op.execute("""
    CREATE TABLE payment_events (
        id         bigserial PRIMARY KEY,
        intent_id  text NOT NULL REFERENCES payment_intents(id),
        old_state  text,
        new_state  text NOT NULL,
        cause      text NOT NULL,
        actor      text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("CREATE INDEX ix_events_intent ON payment_events (intent_id, id)")
    op.execute("""
    CREATE TABLE idempotency_keys (
        id             bigserial PRIMARY KEY,
        environment_id text NOT NULL,
        key            text NOT NULL,
        request_hash   text NOT NULL,
        status_code    integer,
        response_body  text,
        created_at     timestamptz NOT NULL DEFAULT now(),
        UNIQUE (environment_id, key)
    )
    """)


def downgrade() -> None:
    for t in (
        "idempotency_keys",
        "payment_events",
        "payment_intents",
        "api_keys",
        "merchant_environments",
        "merchants",
    ):
        op.execute(f"DROP TABLE {t}")
