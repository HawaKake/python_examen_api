"""GraphQL en lecture seule pour le tableau de bord marchand (lot 7).

N+1 : les sous-champs `events` et `refunds` passent par des DataLoader (une requête SQL par lot,
pas une par intent). Limites : profondeur de requête bornée (API4), pagination plafonnée à 100.
"""

import asyncio
from collections.abc import Callable
from datetime import date, datetime
from functools import partial
from typing import Any

import strawberry
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from strawberry.dataloader import DataLoader
from strawberry.extensions import QueryDepthLimiter
from strawberry.fastapi import GraphQLRouter
from strawberry.types import Info

from app.auth import AuthContext, SecretAuth, Session
from app.domain.payer import mask_phone

MAX_PAGE = 100


class Db:
    """AsyncSession n'accepte pas deux requêtes simultanées : on sérialise les accès.
    (GraphQL exécute les champs racine en parallèle.)"""

    def __init__(self, session: AsyncSession, auth: AuthContext) -> None:
        self.session = session
        self.auth = auth
        self._lock = asyncio.Lock()
        self.queries = 0

    async def rows(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        async with self._lock:
            self.queries += 1
            res = await self.session.execute(text(sql), params)
            return [dict(r) for r in res.mappings()]


@strawberry.type
class EventType:
    old_state: str | None
    new_state: str
    cause: str
    actor: str
    created_at: datetime


@strawberry.type
class RefundType:
    id: str
    amount: int
    created_at: datetime


@strawberry.type
class PaymentIntentType:
    id: str
    livemode: bool
    amount: int
    currency: str
    fee: int
    net: int
    status: str
    payer_phone: str
    operator: str | None
    amount_refunded: int
    created_at: datetime
    expires_at: datetime

    @strawberry.field
    async def events(self, info: Info) -> list[EventType]:
        loader: DataLoader[str, list[EventType]] = info.context["events"]
        return await loader.load(self.id)

    @strawberry.field
    async def refunds(self, info: Info) -> list[RefundType]:
        loader: DataLoader[str, list[RefundType]] = info.context["refunds"]
        return await loader.load(self.id)


@strawberry.type
class DailyVolume:
    day: date
    operator: str
    count: int
    volume: int
    succeeded: int


@strawberry.type
class SuccessRate:
    total: int
    succeeded: int
    failed: int
    rate: float


@strawberry.type
class NetRevenue:
    gross: int
    fees: int
    refunded: int
    net: int  # net marchand = somme des nets encaissés - remboursements


def _intent(row: dict[str, Any]) -> PaymentIntentType:
    return PaymentIntentType(
        id=row["id"],
        livemode=row["livemode"],
        amount=row["amount"],
        currency=row["currency"],
        fee=row["fee"],
        net=row["net"],
        status=row["status"],
        payer_phone=mask_phone(row["payer_phone"]),
        operator=row["operator"],
        amount_refunded=row["amount_refunded"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


SCOPE = "merchant_id = :m AND livemode = :l"
SUCCESS = "status IN ('succeeded','partially_refunded','refunded')"


@strawberry.type
class Query:
    @strawberry.field
    async def payment_intent(self, info: Info, id: str) -> PaymentIntentType | None:
        db: Db = info.context["db"]
        rows = await db.rows(
            f"SELECT * FROM payment_intents WHERE id = :i AND {SCOPE}",
            {"i": id, "m": db.auth.merchant_id, "l": db.auth.livemode},
        )
        return _intent(rows[0]) if rows else None

    @strawberry.field
    async def payment_intents(
        self,
        info: Info,
        status: str | None = None,
        limit: int = 10,
        starting_after: str | None = None,
    ) -> list[PaymentIntentType]:
        db: Db = info.context["db"]
        rows = await db.rows(
            f"SELECT * FROM payment_intents WHERE {SCOPE} "
            "AND (CAST(:s AS text) IS NULL OR status = :s) "
            "AND (CAST(:c AS text) IS NULL OR id < :c) ORDER BY id DESC LIMIT :n",
            {
                "m": db.auth.merchant_id,
                "l": db.auth.livemode,
                "s": status,
                "c": starting_after,
                "n": max(1, min(limit, MAX_PAGE)),
            },
        )
        return [_intent(r) for r in rows]

    @strawberry.field
    async def daily_volumes(self, info: Info, days: int = 7) -> list[DailyVolume]:
        db: Db = info.context["db"]
        rows = await db.rows(
            "SELECT (created_at AT TIME ZONE 'Africa/Dakar')::date AS day, "
            "COALESCE(operator, 'none') AS operator, count(*) AS count, "
            "COALESCE(sum(amount), 0)::bigint AS volume, "
            f"count(*) FILTER (WHERE {SUCCESS}) AS succeeded "
            f"FROM payment_intents WHERE {SCOPE} "
            "AND created_at >= now() - make_interval(days => :d) "
            "GROUP BY 1, 2 ORDER BY 1 DESC, 2",
            {"m": db.auth.merchant_id, "l": db.auth.livemode, "d": max(1, min(days, 366))},
        )
        return [DailyVolume(**r) for r in rows]

    @strawberry.field
    async def success_rate(self, info: Info, days: int = 7) -> SuccessRate:
        db: Db = info.context["db"]
        (r,) = await db.rows(
            f"SELECT count(*) FILTER (WHERE {SUCCESS}) AS succeeded, "
            "count(*) FILTER (WHERE status = 'failed') AS failed "
            f"FROM payment_intents WHERE {SCOPE} "
            "AND created_at >= now() - make_interval(days => :d)",
            {"m": db.auth.merchant_id, "l": db.auth.livemode, "d": max(1, min(days, 366))},
        )
        total = r["succeeded"] + r["failed"]
        return SuccessRate(
            total=total,
            succeeded=r["succeeded"],
            failed=r["failed"],
            rate=(r["succeeded"] / total) if total else 0.0,
        )

    @strawberry.field
    async def net_revenue(self, info: Info, days: int = 7) -> NetRevenue:
        db: Db = info.context["db"]
        (r,) = await db.rows(
            "SELECT COALESCE(sum(amount), 0)::bigint AS gross, COALESCE(sum(fee), 0)::bigint AS fees, "
            "COALESCE(sum(amount_refunded), 0)::bigint AS refunded, "
            "COALESCE(sum(net), 0)::bigint AS net_sum "
            f"FROM payment_intents WHERE {SCOPE} AND {SUCCESS} "
            "AND succeeded_at >= now() - make_interval(days => :d)",
            {"m": db.auth.merchant_id, "l": db.auth.livemode, "d": max(1, min(days, 366))},
        )
        return NetRevenue(
            gross=r["gross"],
            fees=r["fees"],
            refunded=r["refunded"],
            net=r["net_sum"] - r["refunded"],
        )


schema = strawberry.Schema(query=Query, extensions=[partial(QueryDepthLimiter, max_depth=6)])


def _loader(db: Db, sql: str, build: Callable[[dict[str, Any]], Any]) -> DataLoader[str, list[Any]]:
    async def load(keys: list[str]) -> list[list[Any]]:
        rows = await db.rows(
            sql, {"ids": list(keys), "m": db.auth.merchant_id, "l": db.auth.livemode}
        )
        grouped: dict[str, list[Any]] = {k: [] for k in keys}
        for r in rows:
            grouped[r["intent_id"]].append(build(r))
        return [grouped[k] for k in keys]

    return DataLoader(load_fn=load)


async def get_context(auth: SecretAuth, session: Session) -> dict[str, Any]:
    db = Db(session, auth)
    return {
        "db": db,
        # Une seule requête SQL pour tous les intents de la page, filtrée par marchand (BOLA).
        "events": _loader(
            db,
            "SELECT e.intent_id, e.old_state, e.new_state, e.cause, e.actor, e.created_at "
            "FROM payment_events e JOIN payment_intents i ON i.id = e.intent_id "
            "WHERE e.intent_id = ANY(:ids) AND i.merchant_id = :m AND i.livemode = :l "
            "ORDER BY e.id",
            lambda r: EventType(
                old_state=r["old_state"],
                new_state=r["new_state"],
                cause=r["cause"],
                actor=r["actor"],
                created_at=r["created_at"],
            ),
        ),
        "refunds": _loader(
            db,
            "SELECT r.intent_id, r.id, r.amount, r.created_at FROM refunds r "
            "WHERE r.intent_id = ANY(:ids) AND r.merchant_id = :m AND r.livemode = :l "
            "ORDER BY r.created_at",
            lambda r: RefundType(id=r["id"], amount=r["amount"], created_at=r["created_at"]),
        ),
    }


graphql_router = GraphQLRouter(
    schema,
    context_getter=get_context,
    graphql_ide=None,
    allow_queries_via_get=False,
    include_in_schema=False,
)
