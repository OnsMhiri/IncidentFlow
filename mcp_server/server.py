"""MCP server exposing the five read-only Kubernetes tools.

One server process serves one incident. The incident comes from the
INCIDENT_ID environment variable, set by the client that starts the server,
so the model never sees or chooses it.

Run by hand (waits for an MCP client on stdin/stdout):
    INCIDENT_ID=INC-001 uv run python mcp_server/server.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from mcp_server import tools

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

server = FastMCP("incidentflow", log_level="WARNING")


def _incident_id() -> str:
    incident_id = os.environ.get("INCIDENT_ID")
    if not incident_id:
        raise ValueError("INCIDENT_ID is not set for this MCP server")
    return incident_id


@server.tool(annotations=READ_ONLY)
def get_pod_logs(
    service: str, start: str | None = None, end: str | None = None, pod: str | None = None
) -> list[dict[str, Any]]:
    """Read the log lines of a service's pods, optionally limited to a time window.

    start and end are ISO 8601 timestamps in UTC (for example 2026-11-12T13:50:00Z),
    both inclusive. pod limits the result to one pod (full pod name); leave it empty
    to get every pod of the service. Each line has timestamp, pod, container, level
    and message. Returns an empty list if nothing matches."""
    return tools.get_pod_logs(service, start, end, incident_id=_incident_id(), pod=pod)


@server.tool(annotations=READ_ONLY)
def get_pod_status(namespace: str, pod_name: str) -> dict[str, Any]:
    """Get the status of one pod: phase, status, ready, restart count, waiting reason,
    last termination (reason and exit code), image, node, resources and env sources.
    Returns {"error": ...} if the pod does not exist."""
    return tools.get_pod_status(namespace, pod_name, incident_id=_incident_id())


@server.tool(annotations=READ_ONLY)
def get_kubernetes_events(namespace: str) -> list[dict[str, Any]]:
    """List the Kubernetes events of a namespace: type, reason, object, message,
    count, first and last timestamp. Includes events about other services and nodes."""
    return tools.get_kubernetes_events(namespace, incident_id=_incident_id())


@server.tool(annotations=READ_ONLY)
def get_deployment_history(service: str | None = None) -> list[dict[str, Any]]:
    """List recent deployments with id, service, versions, time, summary and rollout status.
    Leave service empty to see every deployment in the namespace, including other services."""
    return tools.get_deployment_history(service, incident_id=_incident_id())


@server.tool(annotations=READ_ONLY)
def get_deployment_diff(deployment_id: str) -> dict[str, Any]:
    """Show exactly what one deployment changed: its commits and every changed field
    with old and new values. Returns {"error": ...} for an unknown deployment id."""
    return tools.get_deployment_diff(deployment_id, incident_id=_incident_id())


if __name__ == "__main__":
    server.run()
