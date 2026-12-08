---
name: double-entry-reconciliation
description: Reconcile external bank or broker statements against the internal double-entry ledger with conservation proofs.
version: 1.0.0
---

# Double-Entry Reconciliation Protocol

1. Fetch external statement entries and internal `ledger_read` balances via the MCP Control Gateway.
2. Propose candidate matches strictly as structured hypotheses; never mutate ledger balances directly.
3. Validate every proposed journal entry through `DoubleEntryLedger.verify_balanced` ($\sum \text{Debits} = \sum \text{Credits}$ per currency).
4. Derive a deterministic idempotency key from `(run_id, step_id, canonical_payload)` before posting.
