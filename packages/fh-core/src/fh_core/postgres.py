"""PostgreSQL repositories enforcing ACID double-entry, bitemporal queries, and audit chains."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from psycopg_pool import AsyncConnectionPool

from fh_core.audit import GENESIS_HASH, AuditEvent, _compute_event_hash
from fh_core.bitemporal import BitemporalFact, _ensure_utc
from fh_core.idempotency import IdempotencyConflictError, payload_digest
from fh_core.ledger import DoubleEntryLedger, JournalEntry, Posting, Side
from fh_core.money import Money


class PostgresBitemporalStore:
    """Multi-tenant PostgreSQL bitemporal store eliminating lookahead bias."""

    def __init__(self, pool: AsyncConnectionPool[Any], tenant_id: str = "default") -> None:
        self._pool = pool
        self._tenant_id = tenant_id

    async def append(self, fact: BitemporalFact) -> None:
        numeric_val = fact.value if isinstance(fact.value, Decimal) else None
        text_val = fact.value if isinstance(fact.value, str) else None
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO bitemporal_facts (
                    tenant_id, entity_id, metric_name, numeric_value, text_value,
                    currency, source_uri, valid_time, known_time
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    self._tenant_id,
                    fact.entity_id,
                    fact.metric_name,
                    numeric_val,
                    text_val,
                    fact.currency,
                    fact.source_uri,
                    fact.valid_time,
                    fact.known_time,
                ),
            )

    async def query(
        self,
        entity_id: str,
        metric_name: str,
        *,
        as_of_known_time: datetime,
        as_of_valid_time: datetime | None = None,
    ) -> BitemporalFact | None:
        cutoff_known = _ensure_utc(as_of_known_time)
        cutoff_valid = _ensure_utc(as_of_valid_time) if as_of_valid_time else cutoff_known
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT entity_id, metric_name, numeric_value, text_value,
                       currency, source_uri, valid_time, known_time
                FROM bitemporal_facts
                WHERE tenant_id = %s
                  AND entity_id = %s
                  AND metric_name = %s
                  AND known_time <= %s
                  AND valid_time <= %s
                ORDER BY valid_time DESC, known_time DESC
                LIMIT 1
                """,
                (
                    self._tenant_id,
                    entity_id.strip().upper(),
                    metric_name.strip().upper(),
                    cutoff_known,
                    cutoff_valid,
                ),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        val: Decimal | str = row[2] if row[2] is not None else str(row[3])
        return BitemporalFact(
            entity_id=row[0],
            metric_name=row[1],
            value=val,
            currency=row[4],
            source_uri=row[5],
            valid_time=row[6],
            known_time=row[7],
        )


class PostgresDoubleEntryLedger:
    """PostgreSQL ACID double-entry ledger backed by deferred DB conservation triggers."""

    def __init__(self, pool: AsyncConnectionPool[Any], tenant_id: str = "default") -> None:
        self._pool = pool
        self._tenant_id = tenant_id

    async def post(
        self,
        *,
        idempotency_key: str,
        description: str,
        postings: tuple[Posting, ...],
    ) -> JournalEntry:
        DoubleEntryLedger.verify_balanced(postings)
        canonical_spec = {
            "description": description,
            "postings": [
                {
                    "account_id": p.account_id,
                    "side": p.side.value,
                    "amount": str(p.money.amount),
                    "currency": p.money.currency,
                }
                for p in postings
            ],
        }
        digest = payload_digest(canonical_spec)

        async with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                """
                SELECT journal_id, payload_digest, posted_at
                FROM ledger_journals
                WHERE idempotency_key = %s
                FOR UPDATE
                """,
                (idempotency_key,),
            )
            existing = await cur.fetchone()
            if existing is not None:
                if existing[1] != digest:
                    raise IdempotencyConflictError(
                        f"Idempotency key {idempotency_key!r} committed with different payload."
                    )
                return JournalEntry(
                    idempotency_key=idempotency_key,
                    description=description,
                    postings=postings,
                    posted_at=existing[2],
                )

            await cur.execute(
                """
                INSERT INTO ledger_journals (
                    tenant_id, idempotency_key, payload_digest, description
                ) VALUES (%s, %s, %s, %s)
                RETURNING journal_id, posted_at
                """,
                (self._tenant_id, idempotency_key, digest, description),
            )
            created = await cur.fetchone()
            assert created is not None
            journal_id, posted_at = created[0], created[1]

            for posting in postings:
                await cur.execute(
                    """
                    INSERT INTO ledger_postings (
                        journal_id, account_id, currency, side, amount
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        journal_id,
                        posting.account_id,
                        posting.money.currency,
                        posting.side.value,
                        posting.money.amount,
                    ),
                )

        return JournalEntry(
            idempotency_key=idempotency_key,
            description=description,
            postings=postings,
            posted_at=posted_at,
        )

    async def balance_of(self, account_id: str, currency: str) -> Money:
        ccy = currency.strip().upper()
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT COALESCE(
                    SUM(CASE WHEN p.side = %s THEN p.amount ELSE -p.amount END),
                    0
                )
                FROM ledger_postings p
                JOIN ledger_journals j ON j.journal_id = p.journal_id
                WHERE j.tenant_id = %s AND p.account_id = %s AND p.currency = %s
                """,
                (Side.DEBIT.value, self._tenant_id, account_id, ccy),
            )
            row = await cur.fetchone()
        amount = Decimal(row[0]) if row is not None else Decimal("0")
        return Money(amount=amount, currency=ccy)


class PostgresAuditLedger:
    """Append-only PostgreSQL hash-chained audit ledger serialized via advisory lock."""

    _LOCK_ID = 74190821

    def __init__(self, pool: AsyncConnectionPool[Any], tenant_id: str = "default") -> None:
        self._pool = pool
        self._tenant_id = tenant_id

    async def append(
        self,
        *,
        run_id: str,
        principal: str,
        event_type: str,
        payload: dict[str, Any],
        timestamp: datetime | None = None,
    ) -> AuditEvent:
        ts = (timestamp or datetime.now(UTC)).astimezone(UTC)
        async with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_ID,))
            await cur.execute(
                """
                SELECT seq_id, event_hash
                FROM audit_events
                ORDER BY seq_id DESC
                LIMIT 1
                """
            )
            last = await cur.fetchone()
            seq = (int(last[0]) + 1) if last is not None else 1
            prev_hash = str(last[1]) if last is not None else GENESIS_HASH
            event_hash = _compute_event_hash(
                seq=seq,
                run_id=run_id,
                principal=principal,
                event_type=event_type,
                payload=payload,
                timestamp=ts,
                prev_hash=prev_hash,
            )
            await cur.execute(
                """
                INSERT INTO audit_events (
                    seq_id, tenant_id, run_id, principal, event_type,
                    payload_json, prev_hash, event_hash, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                """,
                (
                    seq,
                    self._tenant_id,
                    run_id,
                    principal,
                    event_type,
                    json.dumps(payload, default=str),
                    prev_hash,
                    event_hash,
                    ts,
                ),
            )
        return AuditEvent(
            seq=seq,
            run_id=run_id,
            principal=principal,
            event_type=event_type,
            payload=payload,
            timestamp=ts,
            prev_hash=prev_hash,
            event_hash=event_hash,
        )

    async def verify_chain(self) -> bool:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT seq_id, run_id, principal, event_type,
                       payload_json, created_at, prev_hash, event_hash
                FROM audit_events
                ORDER BY seq_id ASC
                """
            )
            rows = await cur.fetchall()

        expected_prev = GENESIS_HASH
        for idx, row in enumerate(rows, start=1):
            seq, run_id, principal, event_type, payload, ts, prev_hash, event_hash = row
            if int(seq) != idx or prev_hash != expected_prev:
                return False
            recomputed = _compute_event_hash(
                seq=int(seq),
                run_id=run_id,
                principal=principal,
                event_type=event_type,
                payload=payload,
                timestamp=ts.astimezone(UTC),
                prev_hash=prev_hash,
            )
            if recomputed != event_hash:
                return False
            expected_prev = event_hash
        return True
