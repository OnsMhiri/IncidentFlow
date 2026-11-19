"""The client side of MCP: starts the server for one incident, gives each agent
only its own tools, and records every tool result in the evidence ledger.

    async with IncidentToolbox("INC-001") as toolbox:
        tools = toolbox.tools_for("log_analyst")          # Groq tool definitions
        evidence = await toolbox.call("log_analyst", "get_pod_logs", {"service": "payment-api"})
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, get_args

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agents.evidence import EvidenceLedger
from agents.schemas import Evidence, Specialist, ToolName

SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "mcp_server" / "server.py"

# The server exposes all five tools. This filter decides who gets which.
ALLOWED_TOOLS: dict[Specialist, tuple[ToolName, ...]] = {
    "log_analyst": ("get_pod_logs",),
    "infrastructure_analyst": ("get_pod_status", "get_kubernetes_events"),
    "deployment_analyst": ("get_deployment_history", "get_deployment_diff"),
}


class ToolNotAllowed(Exception):
    """An agent asked for a tool outside its list."""


class ToolCallFailed(Exception):
    """The MCP server could not run the tool (bad arguments, for example)."""


class IncidentToolbox:
    def __init__(self, incident_id: str, ledger: EvidenceLedger | None = None) -> None:
        self.incident_id = incident_id
        self.ledger = ledger if ledger is not None else EvidenceLedger()
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._tools: dict[str, Any] = {}

    async def __aenter__(self) -> IncidentToolbox:
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_SCRIPT)],
            env={**os.environ, "INCIDENT_ID": self.incident_id},
        )
        try:
            read, write = await self._stack.enter_async_context(stdio_client(params))
            self._session = await self._stack.enter_async_context(ClientSession(read, write))
            await self._session.initialize()
            listed = await self._session.list_tools()
        except BaseException:
            await self._stack.aclose()
            raise
        self._tools = {tool.name: tool for tool in listed.tools}
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._stack.aclose()

    @property
    def server_tools(self) -> list[str]:
        """Every tool the server exposes, before filtering."""
        return sorted(self._tools)

    def tools_for(self, agent: Specialist) -> list[dict[str, Any]]:
        """The agent's allowed tools, in the format Groq's chat API expects."""
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": self._tools[name].description or "",
                    "parameters": self._tools[name].inputSchema,
                },
            }
            for name in ALLOWED_TOOLS[agent]
        ]

    async def call(self, agent: Specialist, tool: str, arguments: dict[str, Any]) -> Evidence:
        """Run one tool for one agent and store the result as evidence."""
        if tool not in ALLOWED_TOOLS[agent]:
            raise ToolNotAllowed(f"{agent} may not call {tool}; allowed: {', '.join(ALLOWED_TOOLS[agent])}")
        if self._session is None:
            raise RuntimeError("IncidentToolbox is not started; use 'async with'")

        response = await self._session.call_tool(tool, arguments)
        if response.isError:
            message = " ".join(getattr(block, "text", "") for block in response.content)
            raise ToolCallFailed(message or f"{tool} failed")

        result = _unwrap(response)
        return self.ledger.record(tool, arguments, agent, result)


def _unwrap(response) -> Any:
    """FastMCP wraps list results as {"result": [...]}; dict results come as-is."""
    data = response.structuredContent
    if data is None:  # fall back to the text content
        texts = [getattr(block, "text", "") for block in response.content]
        return json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]
    if isinstance(data, dict) and set(data) == {"result"}:
        return data["result"]
    return data


assert set(get_args(ToolName)) == {t for tools in ALLOWED_TOOLS.values() for t in tools}, "every tool must belong to one agent"
