"""Tests for the FastAPI control plane, RBAC auth, four-eyes HITL, and Prometheus metrics."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from fh_api.main import create_app
from fh_gateway import PrincipalContext, Role


def test_api_rbac_hitl_four_eyes_and_metrics(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    (skills_dir / "demo-skill").mkdir(parents=True)
    (skills_dir / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo\nversion: 1.0.0\n---\n\nBody\n",
        encoding="utf-8",
    )

    app = create_app(
        skills_dir=skills_dir,
        hitl_db_path=tmp_path / "hitl.sqlite3",
    )
    auth = app.state.auth_manager
    analyst_jwt = auth.issue_jwt(
        PrincipalContext(principal="alice", tenant_id="acme", role=Role.ANALYST)
    )
    approver_jwt = auth.issue_jwt(
        PrincipalContext(principal="bob", tenant_id="acme", role=Role.RISK_APPROVER)
    )
    auth.register_api_key(
        "viewer-key-123",
        PrincipalContext(principal="readonly_bot", tenant_id="acme", role=Role.VIEWER),
    )

    client = TestClient(app)

    # Unauthenticated health/ready/metrics work; protected routes return 401
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
    assert client.get("/skills").status_code == 401

    # API key auth with VIEWER role can list skills, cannot toggle kill switch (403)
    skills = client.get("/skills", headers={"X-API-Key": "viewer-key-123"})
    assert skills.status_code == 200
    assert skills.json()[0]["name"] == "demo-skill"

    forbidden_ks = client.post(
        "/kill-switch",
        headers={"X-API-Key": "viewer-key-123"},
        json={"active": True, "reason": "unauthorized"},
    )
    assert forbidden_ks.status_code == 403

    # Analyst creates an HITL approval request
    created = client.post(
        "/approvals",
        headers={"Authorization": f"Bearer {analyst_jwt}"},
        json={
            "run_id": "run-hitl-1",
            "tool_name": "paper_order",
            "amount_usd": "12500.00",
            "request_payload": {"ticker": "AAPL", "qty": "50"},
            "reason": "Exceeds autonomous threshold",
        },
    )
    assert created.status_code == 201
    approval_id = created.json()["approval_id"]

    # Approver approves (four-eyes enforced; analyst lacks role, self-approval blocked)
    approved = client.post(
        f"/approvals/{approval_id}/approve",
        headers={"Authorization": f"Bearer {approver_jwt}"},
        json={"note": "Verified against 10-K"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"

    # Re-deciding an already decided approval returns 409 Conflict
    duplicate = client.post(
        f"/approvals/{approval_id}/reject",
        headers={"Authorization": f"Bearer {approver_jwt}"},
        json={"note": "Too late"},
    )
    assert duplicate.status_code == 409

    # Risk approver toggles kill switch and verifies audit chain
    ks = client.post(
        "/kill-switch",
        headers={"Authorization": f"Bearer {approver_jwt}"},
        json={"active": True, "reason": "drill"},
    )
    assert ks.status_code == 200
    assert ks.json()["kill_switch_active"] is True

    audit = client.get("/audit/verify", headers={"Authorization": f"Bearer {analyst_jwt}"})
    assert audit.status_code == 200
    assert audit.json()["valid"] is True

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "fh_kill_switch_active 1" in metrics.text
    assert 'fh_hitl_decisions_total{outcome="approved"} 1' in metrics.text


def test_api_readyz_returns_503_when_dependency_unhealthy(tmp_path: Path) -> None:
    app = create_app(
        skills_dir=tmp_path / "skills",
        hitl_db_path=tmp_path / "hitl.sqlite3",
        readiness_check=lambda: False,
    )
    client = TestClient(app)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"
