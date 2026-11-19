"""Shared helper for the MCP tests: start a real MCP server for one incident."""

import asyncio

import pytest

from agents.toolbox import IncidentToolbox

FIVE_TOOLS = {"get_pod_logs", "get_pod_status", "get_kubernetes_events", "get_deployment_history", "get_deployment_diff"}


@pytest.fixture
def with_toolbox():
    """with_toolbox("INC-001", check) starts the server, runs `async def check(toolbox)`
    and returns what it returns. The server stops afterwards."""

    def run(incident_id, check):
        async def go():
            async with IncidentToolbox(incident_id) as toolbox:
                return await check(toolbox)

        return asyncio.run(go())

    return run
