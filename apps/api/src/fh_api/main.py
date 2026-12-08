"""FastAPI control plane with RBAC auth, persistent HITL queue, metrics, and kill switch."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from fh_core.audit import AuditLedger
from fh_core.money import StrictDecimal
from fh_gateway.auth import (
    AuthenticationError,
    AuthTokenManager,
    PrincipalContext,
    Role,
)
from fh_gateway.gateway import MCPControlGateway
from fh_gateway.hitl import ApprovalStatus, HITLConflictError, SQLiteHITLApprovalStore
from fh_gateway.jit import JITCapabilityIssuer
from fh_harness.skills import SkillLibrary
from pydantic import BaseModel, Field

from fh_api.metrics import MetricsRegistry


class KillSwitchPayload(BaseModel):
    active: bool
    reason: str = Field(min_length=1)


class CreateApprovalPayload(BaseModel):
    run_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    amount_usd: StrictDecimal
    request_payload: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=1)


class ApprovalDecisionPayload(BaseModel):
    note: str = ""


def authenticate(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> PrincipalContext:
    """Authenticate Bearer JWT or X-API-Key against the app's AuthTokenManager."""
    auth_manager: AuthTokenManager = request.app.state.auth_manager
    try:
        if authorization and authorization.startswith("Bearer "):
            raw_token = authorization.removeprefix("Bearer ").strip()
            return auth_manager.authenticate_bearer(raw_token)
        if x_api_key:
            return auth_manager.authenticate_api_key(x_api_key)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required (Bearer JWT or X-API-Key).",
    )


def require_role(min_role: Role) -> Callable[[PrincipalContext], PrincipalContext]:
    """Build a FastAPI dependency enforcing minimum RBAC role."""

    def _checker(
        ctx: Annotated[PrincipalContext, Depends(authenticate)],
    ) -> PrincipalContext:
        if not ctx.has_at_least(min_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {min_role.value} or higher is required.",
            )
        return ctx

    return _checker


ViewerPrincipal = Annotated[PrincipalContext, Depends(require_role(Role.VIEWER))]
AnalystPrincipal = Annotated[PrincipalContext, Depends(require_role(Role.ANALYST))]
ApproverPrincipal = Annotated[PrincipalContext, Depends(require_role(Role.RISK_APPROVER))]


def create_app(
    *,
    skills_dir: Path | None = None,
    hitl_db_path: Path | None = None,
    jit_secret: str = "dev-replace-in-production-with-32-byte-secret",
    jwt_secret: str = "dev-jwt-replace-in-production-32-byte-secret",
    readiness_check: Callable[[], bool] | None = None,
) -> FastAPI:
    """Construct a production-hardened FastAPI control-plane instance."""
    app = FastAPI(title="Financial-Harness Control Plane", version="0.2.0")
    audit_ledger = AuditLedger()
    jit_issuer = JITCapabilityIssuer(secret=jit_secret)
    auth_manager = AuthTokenManager(jwt_secret=jwt_secret)
    gateway = MCPControlGateway(audit_ledger=audit_ledger, jit_issuer=jit_issuer)
    skills = SkillLibrary(skills_dir or Path("skills"))
    hitl_store = SQLiteHITLApprovalStore(
        hitl_db_path or Path("workspace_runs/hitl_approvals.sqlite3")
    )
    metrics = MetricsRegistry()

    app.state.audit_ledger = audit_ledger
    app.state.auth_manager = auth_manager
    app.state.gateway = gateway
    app.state.skills = skills
    app.state.hitl_store = hitl_store
    app.state.metrics = metrics

    @app.middleware("http")
    async def record_metrics_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        metrics.record_request(request.method, request.url.path, response.status_code)
        metrics.kill_switch_active = 1 if gateway.kill_switch_active else 0
        metrics.audit_events_total = len(audit_ledger.events)
        return response

    @app.get("/healthz")
    @app.get("/health")
    def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "kill_switch_active": gateway.kill_switch_active,
            "audit_events": len(audit_ledger.events),
        }

    @app.get("/readyz")
    def readyz(response: Response) -> dict[str, Any]:
        ok = readiness_check() if readiness_check is not None else True
        if not ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "not_ready"}
        return {"status": "ready"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def prometheus_metrics() -> str:
        metrics.kill_switch_active = 1 if gateway.kill_switch_active else 0
        metrics.audit_events_total = len(audit_ledger.events)
        return metrics.render_prometheus()

    @app.post("/kill-switch")
    def toggle_kill_switch(
        body: KillSwitchPayload,
        ctx: ApproverPrincipal,
    ) -> dict[str, Any]:
        gateway.set_kill_switch(body.active, principal=ctx.principal, reason=body.reason)
        return {"kill_switch_active": gateway.kill_switch_active, "by": ctx.principal}

    @app.get("/audit/verify")
    def verify_audit(_ctx: AnalystPrincipal) -> dict[str, Any]:
        return {
            "valid": audit_ledger.verify_chain(),
            "event_count": len(audit_ledger.events),
        }

    @app.get("/skills")
    def list_skills(_ctx: ViewerPrincipal) -> list[dict[str, str]]:
        return [s.model_dump() for s in skills.list_summaries()]

    @app.post("/approvals", status_code=status.HTTP_201_CREATED)
    def create_approval(
        body: CreateApprovalPayload,
        ctx: AnalystPrincipal,
    ) -> dict[str, Any]:
        record = hitl_store.create(
            tenant_id=ctx.tenant_id,
            run_id=body.run_id,
            requester=ctx.principal,
            tool_name=body.tool_name,
            amount_usd=Decimal(body.amount_usd),
            request_payload=body.request_payload,
            reason=body.reason,
        )
        audit_ledger.append(
            run_id=body.run_id,
            principal=ctx.principal,
            event_type="hitl_approval_requested",
            payload={"approval_id": record.approval_id, "tool_name": body.tool_name},
        )
        return record.model_dump(mode="json")

    @app.get("/approvals")
    def list_approvals(
        ctx: ViewerPrincipal,
        approval_status: ApprovalStatus | None = None,
    ) -> list[dict[str, Any]]:
        rows = hitl_store.list_by_status(tenant_id=ctx.tenant_id, status=approval_status)
        return [r.model_dump(mode="json") for r in rows]

    def _handle_hitl_decision(
        approval_id: str,
        approve: bool,
        note: str,
        ctx: PrincipalContext,
    ) -> dict[str, Any]:
        try:
            updated = hitl_store.decide(
                approval_id=approval_id,
                approver=ctx.principal,
                approve=approve,
                note=note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except HITLConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

        outcome = "approved" if approve else "rejected"
        metrics.hitl_decisions_total[outcome] += 1
        audit_ledger.append(
            run_id=updated.run_id,
            principal=ctx.principal,
            event_type=f"hitl_{outcome}",
            payload={"approval_id": approval_id, "note": note},
        )
        return updated.model_dump(mode="json")

    @app.post("/approvals/{approval_id}/approve")
    def approve_request(
        approval_id: str,
        body: ApprovalDecisionPayload,
        ctx: ApproverPrincipal,
    ) -> dict[str, Any]:
        return _handle_hitl_decision(approval_id, True, body.note, ctx)

    @app.post("/approvals/{approval_id}/reject")
    def reject_request(
        approval_id: str,
        body: ApprovalDecisionPayload,
        ctx: ApproverPrincipal,
    ) -> dict[str, Any]:
        return _handle_hitl_decision(approval_id, False, body.note, ctx)

    return app


app = create_app()
