"""Comparaison relevé opérateur <-> ledger avec Polars (fonction pure, sans base de données).

Pourquoi Polars plutôt que pandas : typage strict des colonnes (montants entiers, jamais de float
silencieux), jointure externe explicite et rapide, dépendance plus légère. Voir ADR.
"""

import io
from dataclasses import dataclass, field

import polars as pl

KINDS = ("missing_in_ledger", "missing_in_statement", "amount_mismatch", "duplicate")
REQUIRED_COLUMNS = ("operator_ref", "reference", "amount", "status")


class StatementFormatError(ValueError):
    pass


@dataclass(frozen=True)
class Finding:
    kind: str
    operator_ref: str | None
    intent_id: str | None
    ledger_amount: int | None
    statement_amount: int | None
    detail: str


@dataclass
class CompareResult:
    findings: list[Finding] = field(default_factory=list)
    matched_intent_ids: list[str] = field(default_factory=list)


def parse_statement(csv_text: str) -> pl.DataFrame:
    try:
        df = pl.read_csv(
            io.StringIO(csv_text),
            schema_overrides={
                "operator_ref": pl.Utf8,
                "reference": pl.Utf8,
                "amount": pl.Int64,
                "status": pl.Utf8,
            },
        )
    except Exception as exc:  # noqa: BLE001
        raise StatementFormatError(f"unreadable statement: {exc}") from None
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise StatementFormatError(f"missing columns: {', '.join(missing)}")
    return df.select(REQUIRED_COLUMNS)


def compare(ledger_rows: list[dict[str, object]], statement_csv: str) -> CompareResult:
    """`ledger_rows` : paiements réussis du jour (intent_id, operator_ref, amount)."""
    stmt = parse_statement(statement_csv).filter(pl.col("status") == "success")
    ledger = pl.DataFrame(
        ledger_rows,
        schema={"intent_id": pl.Utf8, "operator_ref": pl.Utf8, "amount": pl.Int64},
    ).rename({"amount": "ledger_amount"})
    result = CompareResult()

    # Doublons : une même référence opérateur apparaît plusieurs fois dans le relevé.
    counts = stmt.group_by("operator_ref", maintain_order=True).agg(
        pl.len().alias("n"), pl.col("amount").first().alias("statement_amount")
    )
    duplicated = counts.filter(pl.col("n") > 1)
    dup_refs = set(duplicated["operator_ref"].to_list())
    for r in duplicated.iter_rows(named=True):
        result.findings.append(
            Finding(
                "duplicate",
                r["operator_ref"],
                None,
                None,
                r["statement_amount"],
                f"reference appears {r['n']} times in the statement",
            )
        )

    unique = stmt.unique(subset="operator_ref", keep="first", maintain_order=True).select(
        "operator_ref", pl.col("amount").alias("statement_amount")
    )
    joined = ledger.join(unique, on="operator_ref", how="full", coalesce=True)
    for r in joined.iter_rows(named=True):
        ref, intent, la, sa = (
            r["operator_ref"],
            r["intent_id"],
            r["ledger_amount"],
            r["statement_amount"],
        )
        if sa is None:
            result.findings.append(
                Finding(
                    "missing_in_statement",
                    ref,
                    intent,
                    la,
                    None,
                    "payment in ledger but absent from the operator statement",
                )
            )
        elif la is None:
            result.findings.append(
                Finding(
                    "missing_in_ledger",
                    ref,
                    None,
                    None,
                    sa,
                    "line in the operator statement but absent from the ledger",
                )
            )
        elif la != sa:
            result.findings.append(
                Finding(
                    "amount_mismatch",
                    ref,
                    intent,
                    la,
                    sa,
                    f"ledger amount {la} differs from statement amount {sa}",
                )
            )
        elif ref not in dup_refs:
            result.matched_intent_ids.append(str(intent))
    return result
