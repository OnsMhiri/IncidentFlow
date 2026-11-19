"""List the MCP server's tools and call each one through MCP.

    uv run python scripts/mcp_check.py            # scenario 1
    uv run python scripts/mcp_check.py INC-003
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.toolbox import ALLOWED_TOOLS, IncidentToolbox
from mcp_server.tools import get_alert


def owner(tool: str) -> str:
    return next(agent for agent, tools in ALLOWED_TOOLS.items() if tool in tools)


async def main(incident_id: str) -> None:
    alert = get_alert(incident_id)
    async with IncidentToolbox(incident_id) as toolbox:
        print(f"MCP server for {incident_id} exposes {len(toolbox.server_tools)} tools:")
        for name in toolbox.server_tools:
            read_only = toolbox._tools[name].annotations.readOnlyHint
            print(f"  {name:<24} read-only={read_only}  used by {owner(name)}")

        history_call = await toolbox.call("deployment_analyst", "get_deployment_history", {})
        calls = [
            ("get_pod_logs", {"service": alert["service"], "end": alert["fired_at"]}),
            ("get_pod_status", {"namespace": alert["namespace"], "pod_name": alert["pod"]}),
            ("get_kubernetes_events", {"namespace": alert["namespace"]}),
            ("get_deployment_diff", {"deployment_id": history_call.result[-1]["deployment_id"]}),
        ]
        print("\nCalls through MCP:")
        print(f"  {history_call.id} get_deployment_history {{}} -> {len(history_call.result)} deployments")
        for tool, args in calls:
            evidence = await toolbox.call(owner(tool), tool, args)
            size = f"{len(evidence.result)} items" if isinstance(evidence.result, list) else "1 object"
            print(f"  {evidence.id} {tool} {args} -> {size}")

        print(f"\nLedger holds {len(toolbox.ledger)} pieces of evidence: {sorted(toolbox.ledger.ids())}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "INC-001"))
