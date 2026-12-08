"""Public exports for fh-gateway."""

from fh_gateway.auth import (
    AuthenticationError,
    AuthorizationError,
    AuthTokenManager,
    PrincipalContext,
    Role,
)
from fh_gateway.dlp import mask_pii_and_npi, scan_prompt_injection
from fh_gateway.gateway import (
    GatewayPolicyDeniedError,
    HITLApprovalRequiredError,
    MCPControlGateway,
    MCPToolCallRequest,
    MCPToolDefinition,
    MCPToolResponse,
)
from fh_gateway.hitl import (
    ApprovalStatus,
    HITLApprovalRecord,
    HITLConflictError,
    SQLiteHITLApprovalStore,
)
from fh_gateway.jit import CapabilityError, JITCapabilityIssuer, JITCapabilityToken
from fh_gateway.mcp_client import MCPHttpClient, MCPRemoteError, register_remote_mcp_tools
from fh_gateway.policy import (
    EmbeddedPolicyEvaluator,
    EnvironmentMode,
    OpaHttpEvaluator,
    PolicyDecision,
    PolicyEvaluator,
    PolicyInput,
    ToolAccess,
)

__all__ = [
    "ApprovalStatus",
    "AuthTokenManager",
    "AuthenticationError",
    "AuthorizationError",
    "CapabilityError",
    "EmbeddedPolicyEvaluator",
    "EnvironmentMode",
    "GatewayPolicyDeniedError",
    "HITLApprovalRecord",
    "HITLApprovalRequiredError",
    "HITLConflictError",
    "JITCapabilityIssuer",
    "JITCapabilityToken",
    "MCPControlGateway",
    "MCPHttpClient",
    "MCPRemoteError",
    "MCPToolCallRequest",
    "MCPToolDefinition",
    "MCPToolResponse",
    "OpaHttpEvaluator",
    "PolicyDecision",
    "PolicyEvaluator",
    "PolicyInput",
    "PrincipalContext",
    "Role",
    "SQLiteHITLApprovalStore",
    "ToolAccess",
    "mask_pii_and_npi",
    "register_remote_mcp_tools",
    "scan_prompt_injection",
]
