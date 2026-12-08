-- Core schema for Financial-Harness: Multi-tenant Bitemporal Facts, Double-Entry Ledger
-- with DB-level conservation trigger, Cryptographic Idempotency Keys, Durable Checkpoints,
-- Append-Only Hash-Chained Audit Log with immutability trigger, HITL Approvals, and Skills.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Bitemporal Fact Store (eliminates lookahead bias)
CREATE TABLE IF NOT EXISTS bitemporal_facts (
    fact_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    entity_id       TEXT NOT NULL,
    metric_name     TEXT NOT NULL,
    numeric_value   NUMERIC(30, 10),
    text_value      TEXT,
    currency        TEXT,
    source_uri      TEXT NOT NULL,
    valid_time      TIMESTAMPTZ NOT NULL,
    known_time      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (known_time >= valid_time)
);

CREATE INDEX IF NOT EXISTS idx_bitemporal_lookup
    ON bitemporal_facts (tenant_id, entity_id, metric_name, valid_time DESC, known_time DESC);

-- 2. Double-Entry Ledger (strict NUMERIC precision, zero floats, DB conservation trigger)
CREATE TABLE IF NOT EXISTS ledger_journals (
    journal_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_digest  TEXT NOT NULL,
    description     TEXT NOT NULL,
    posted_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ledger_postings (
    posting_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    journal_id      UUID NOT NULL REFERENCES ledger_journals(journal_id) ON DELETE RESTRICT,
    account_id      TEXT NOT NULL,
    currency        TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('DEBIT', 'CREDIT')),
    amount          NUMERIC(30, 10) NOT NULL CHECK (amount > 0)
);

CREATE OR REPLACE FUNCTION enforce_double_entry_conservation()
RETURNS TRIGGER AS $$
DECLARE
    v_journal_id UUID;
    v_imbalanced_count INTEGER;
    v_posting_count INTEGER;
BEGIN
    v_journal_id := COALESCE(NEW.journal_id, OLD.journal_id);

    SELECT COUNT(*) INTO v_posting_count
    FROM ledger_postings
    WHERE journal_id = v_journal_id;

    IF v_posting_count < 2 THEN
        RAISE EXCEPTION 'Double-entry invariant violated: journal % has fewer than 2 postings', v_journal_id;
    END IF;

    SELECT COUNT(*) INTO v_imbalanced_count
    FROM (
        SELECT currency,
               SUM(CASE WHEN side = 'DEBIT' THEN amount ELSE -amount END) AS net
        FROM ledger_postings
        WHERE journal_id = v_journal_id
        GROUP BY currency
        HAVING SUM(CASE WHEN side = 'DEBIT' THEN amount ELSE -amount END) <> 0
    ) imbalanced;

    IF v_imbalanced_count > 0 THEN
        RAISE EXCEPTION 'Double-entry invariant violated: Debits != Credits for journal %', v_journal_id;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_ledger_conservation ON ledger_postings;
CREATE CONSTRAINT TRIGGER trg_ledger_conservation
    AFTER INSERT OR UPDATE OR DELETE ON ledger_postings
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION enforce_double_entry_conservation();

-- 3. Durable Execution Checkpoints (DBOS-style step journal)
CREATE TABLE IF NOT EXISTS durable_checkpoints (
    run_id          TEXT NOT NULL,
    step_index      INTEGER NOT NULL,
    step_name       TEXT NOT NULL,
    status          TEXT NOT NULL,
    result_json     JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, step_index)
);

-- 4. Append-Only Cryptographic Hash-Chained Audit Ledger (immutable via DB trigger)
CREATE TABLE IF NOT EXISTS audit_events (
    seq_id          BIGSERIAL PRIMARY KEY,
    event_id        UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    run_id          TEXT NOT NULL,
    principal       TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    payload_json    JSONB NOT NULL,
    prev_hash       TEXT NOT NULL,
    event_hash      TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE FUNCTION forbid_audit_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is strictly append-only; UPDATE and DELETE are forbidden';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_immutable ON audit_events;
CREATE TRIGGER trg_audit_immutable
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW
    EXECUTE FUNCTION forbid_audit_mutation();

-- 5. Persistent HITL Approval Queue (four-eyes cryptographic sign-off)
CREATE TABLE IF NOT EXISTS hitl_approvals (
    approval_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    run_id          TEXT NOT NULL,
    requester       TEXT NOT NULL,
    tool_name       TEXT NOT NULL,
    amount_usd      NUMERIC(30, 10) NOT NULL,
    payload_digest  TEXT NOT NULL,
    request_json    JSONB NOT NULL,
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED')),
    approver        TEXT,
    decision_note   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_hitl_pending
    ON hitl_approvals (tenant_id, status, created_at DESC);

-- 6. Versioned Skill Registry
CREATE TABLE IF NOT EXISTS skill_versions (
    skill_name      TEXT NOT NULL,
    version         TEXT NOT NULL,
    description     TEXT NOT NULL,
    body_markdown   TEXT NOT NULL,
    promoted_by     TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (skill_name, version)
);
