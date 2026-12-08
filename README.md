# Financial-Harness

A production-oriented, **self-correcting, self-healing, and self-evolving** financial AI agent harness built as a `uv` workspace monorepo.

## Architecture Overview

- **`packages/fh-core`** — Deterministic financial invariants: strict `Decimal`-only `Money` and `Quantity` (bans IEEE-754 `float`), bitemporal fact store & `BitemporalStateProxy` (prevents lookahead bias), `DoubleEntryLedger` ($\sum \text{Debits} = \sum \text{Credits}$), cryptographic idempotency keys, and SHA-256 hash-chained `AuditLedger`.
- **`packages/fh-gateway`** — Zero-trust `MCPControlGateway`: embedded deterministic policy & optional OPA HTTP sidecar (`infra/opa/policies/financial_guardrails.rego`), HITL approval gates, ephemeral HMAC-signed JIT capability tokens, PII/NPI DLP masking, and prompt-injection scanning.
- **`packages/fh-harness`** — Runtime engine:
  - **Self-Correction:** `FinancialHarnessRuntime` Planner–Executor–Verifier loop, AST-guarded `DecimalSandboxREPL`, and `OutputGroundingGate` that verifies numeric outputs against authoritative tool citations or REPL outputs.
  - **Self-Healing:** `DurableRunner` with `SQLiteCheckpointStore` (and Postgres/DBOS-ready schema in `infra/postgres/init.sql`) for crash-safe deterministic replay, plus `CircuitBreaker` tripping the gateway kill switch on failure streaks or spend velocity breaches.
  - **Self-Evolution:** Progressive-disclosure `SkillLibrary`, `TraceMiner`, and GRASP-style `AdmissionGate` requiring strict improvement within a zero-regression budget before promoting skill patches.
- **`packages/fh-evals`** — `RegressionSuite` & `EvalCase` runner wired into the `AdmissionGate`.
- **`apps/api`** — FastAPI control plane (`/health`, `/kill-switch`, `/audit/verify`, `/skills`).

## Quickstart

```bash
uv sync --all-packages --dev
uv run pytest -v
uv run ruff check packages apps tests
uv run mypy packages apps tests
```

Optional local infrastructure (PostgreSQL 16 + OPA):

```bash
docker compose up -d
```
