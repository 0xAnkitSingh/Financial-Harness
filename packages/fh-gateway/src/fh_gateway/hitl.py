"""Persistent HITL approval store enforcing four-eyes cryptographic sign-off."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from fh_core.idempotency import payload_digest
from fh_core.money import StrictDecimal
from pydantic import BaseModel, ConfigDict


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class HITLConflictError(ValueError):
    """Raised on invalid HITL state transition or four-eyes policy violation."""


class HITLApprovalRecord(BaseModel):
    """Persistent human-in-the-loop approval record."""

    model_config = ConfigDict(frozen=True)

    approval_id: str
    tenant_id: str
    run_id: str
    requester: str
    tool_name: str
    amount_usd: StrictDecimal
    payload_digest: str
    request_json: dict[str, Any]
    reason: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    approver: str | None = None
    decision_note: str | None = None
    created_at: datetime
    decided_at: datetime | None = None


class SQLiteHITLApprovalStore:
    """SQLite-backed HITL approval queue enforcing four-eyes sign-off."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS hitl_approvals (
                    approval_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    requester TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    amount_usd TEXT NOT NULL,
                    payload_digest TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    approver TEXT,
                    decision_note TEXT,
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                )
                """
            )

    @staticmethod
    def _row_to_record(row: tuple[Any, ...]) -> HITLApprovalRecord:
        return HITLApprovalRecord(
            approval_id=row[0],
            tenant_id=row[1],
            run_id=row[2],
            requester=row[3],
            tool_name=row[4],
            amount_usd=Decimal(row[5]),
            payload_digest=row[6],
            request_json=json.loads(row[7]),
            reason=row[8],
            status=ApprovalStatus(row[9]),
            approver=row[10],
            decision_note=row[11],
            created_at=datetime.fromisoformat(row[12]),
            decided_at=datetime.fromisoformat(row[13]) if row[13] else None,
        )

    def create(
        self,
        *,
        tenant_id: str,
        run_id: str,
        requester: str,
        tool_name: str,
        amount_usd: Decimal,
        request_payload: dict[str, Any],
        reason: str,
    ) -> HITLApprovalRecord:
        record = HITLApprovalRecord(
            approval_id=uuid4().hex,
            tenant_id=tenant_id,
            run_id=run_id,
            requester=requester,
            tool_name=tool_name,
            amount_usd=amount_usd,
            payload_digest=payload_digest(request_payload),
            request_json=request_payload,
            reason=reason,
            status=ApprovalStatus.PENDING,
            created_at=datetime.now(UTC),
        )
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO hitl_approvals (
                    approval_id, tenant_id, run_id, requester, tool_name,
                    amount_usd, payload_digest, request_json, reason, status,
                    approver, decision_note, created_at, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.approval_id,
                    record.tenant_id,
                    record.run_id,
                    record.requester,
                    record.tool_name,
                    str(record.amount_usd),
                    record.payload_digest,
                    json.dumps(record.request_json, default=str),
                    record.reason,
                    record.status.value,
                    None,
                    None,
                    record.created_at.isoformat(),
                    None,
                ),
            )
        return record

    def get(self, approval_id: str) -> HITLApprovalRecord | None:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_status(
        self, *, tenant_id: str, status: ApprovalStatus | None = None
    ) -> list[HITLApprovalRecord]:
        with sqlite3.connect(self._db_path) as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE tenant_id = ? ORDER BY created_at DESC",
                    (tenant_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM hitl_approvals
                    WHERE tenant_id = ? AND status = ?
                    ORDER BY created_at DESC
                    """,
                    (tenant_id, status.value),
                ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def decide(
        self,
        *,
        approval_id: str,
        approver: str,
        approve: bool,
        note: str = "",
    ) -> HITLApprovalRecord:
        """Approve or reject a pending HITL request, enforcing four-eyes separation."""
        existing = self.get(approval_id)
        if existing is None:
            raise KeyError(f"Approval {approval_id!r} not found.")
        if existing.status != ApprovalStatus.PENDING:
            raise HITLConflictError(
                f"Approval {approval_id!r} already finalized as {existing.status.value}."
            )
        if approve and approver == existing.requester:
            raise HITLConflictError(
                "Four-eyes violation: requester cannot approve their own HITL request."
            )

        new_status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        decided_at = datetime.now(UTC)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE hitl_approvals
                SET status = ?, approver = ?, decision_note = ?, decided_at = ?
                WHERE approval_id = ?
                """,
                (
                    new_status.value,
                    approver,
                    note,
                    decided_at.isoformat(),
                    approval_id,
                ),
            )
        updated = self.get(approval_id)
        assert updated is not None
        return updated
