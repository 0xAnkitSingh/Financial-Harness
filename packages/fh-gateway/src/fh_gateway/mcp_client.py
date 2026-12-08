"""JSON-RPC 2.0 MCP client for connecting remote financial MCP servers behind the gateway."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx

from fh_gateway.gateway import MCPControlGateway, MCPToolDefinition
from fh_gateway.policy import ToolAccess


class MCPRemoteError(RuntimeError):
    """Raised when a remote MCP server returns a JSON-RPC error."""


class MCPHttpClient:
    """Streamable HTTP JSON-RPC 2.0 client for external MCP servers."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = endpoint_url
        self._timeout = timeout_seconds
        self._transport = transport

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": method,
            "params": params or {},
        }
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await client.post(self._url, json=payload)
            resp.raise_for_status()
            body = resp.json()
        if "error" in body and body["error"] is not None:
            raise MCPRemoteError(f"MCP error from {self._url}: {body['error']}")
        return body.get("result")

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._rpc("tools/list")
        tools = result.get("tools", []) if isinstance(result, dict) else []
        return list(tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await self._rpc("tools/call", {"name": name, "arguments": arguments})


async def register_remote_mcp_tools(
    *,
    gateway: MCPControlGateway,
    client: MCPHttpClient,
    access_overrides: dict[str, ToolAccess] | None = None,
    source_uri_prefix: str = "mcp://remote",
) -> list[str]:
    """Discover remote MCP tools and register them behind MCPControlGateway policies."""
    tools = await client.list_tools()
    overrides = access_overrides or {}
    registered: list[str] = []

    for tool_meta in tools:
        name = str(tool_meta["name"])
        access = overrides.get(name, ToolAccess.READ)

        async def _handler(args: dict[str, Any], tool_name: str = name) -> Any:
            return await client.call_tool(tool_name, args)

        gateway.register_tool(
            MCPToolDefinition(
                name=name,
                access=access,
                source_uri_prefix=source_uri_prefix,
                handler=_handler,
            )
        )
        registered.append(name)

    return registered
