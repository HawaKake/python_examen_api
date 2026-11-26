"""refunds, webhook endpoints, outbox events, webhook deliveries"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE refunds (
        id          text PRIMARY KEY,
        intent_id   text NOT NULL REFERENCES payment_intents(id),
        merchant_id text NOT NULL REFERENCES merchants(id),
        livemode    boolean NOT NULL,
        amount      bigint NOT NULL CHECK (amount > 0),
        status      text NOT NULL DEFAULT 'succeeded',
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("CREATE INDEX ix_refunds_intent ON refunds (intent_id)")
    op.execute("""
    CREATE TABLE webhook_endpoints (
        id          text PRIMARY KEY,
        merchant_id text NOT NULL REFERENCES merchants(id),
        livemode    boolean NOT NULL,
        url         text NOT NULL,
        secret      text NOT NULL,
        events      text[] NOT NULL,
        enabled     boolean NOT NULL DEFAULT true,
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("CREATE INDEX ix_endpoints_merchant ON webhook_endpoints (merchant_id, livemode)")
    op.execute("""
    CREATE TABLE outbox_events (
        id          text PRIMARY KEY,
        merchant_id text NOT NULL REFERENCES merchants(id),
        livemode    boolean NOT NULL,
        type        text NOT NULL,
        payload     jsonb NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """)
    op.execute("""
    CREATE TABLE webhook_deliveries (
        id               bigserial PRIMARY KEY,
        event_id         text NOT NULL REFERENCES outbox_events(id),
        endpoint_id      text NOT NULL REFERENCES webhook_endpoints(id),
        status           text NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','delivered','dead')),
        attempts         integer NOT NULL DEFAULT 0,
        next_attempt_at  timestamptz NOT NULL DEFAULT now(),
        last_error       text,
        last_status_code integer,
        delivered_at     timestamptz,
        created_at       timestamptz NOT NULL DEFAULT now(),
        UNIQUE (event_id, endpoint_id)
    )
    """)
    op.execute(
        "CREATE INDEX ix_deliveries_due ON webhook_deliveries (next_attempt_at) "
        "WHERE status = 'pending'"
    )


def downgrade() -> None:
    for t in ("webhook_deliveries", "outbox_events", "webhook_endpoints", "refunds"):
        op.execute(f"DROP TABLE {t}")
