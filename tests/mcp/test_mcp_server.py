"""The MCP server (mcp_server/server.py), through a real MCP connection.

The archive room: it exposes the five tools and serves one incident."""

import pytest

from agents.toolbox import ToolCallFailed

from conftest import FIVE_TOOLS


def test_exposes_exactly_the_five_read_only_tools(with_toolbox):
    async def check(toolbox):
        assert set(toolbox.server_tools) == FIVE_TOOLS
        for name in FIVE_TOOLS:
            annotations = toolbox._tools[name].annotations
            assert annotations.readOnlyHint is True
            assert annotations.destructiveHint is False

    with_toolbox("INC-001", check)


def test_model_never_sees_incident_id(with_toolbox):
    async def check(toolbox):
        for name in FIVE_TOOLS:
            assert "incident_id" not in toolbox._tools[name].inputSchema["properties"]

    with_toolbox("INC-001", check)


@pytest.mark.parametrize("incident_id, pod", [
    ("INC-001", "payment-api-7d89f6c5b4-q8x2m"),
    ("INC-002", "order-service-6c9f7d8b5d-wq4rz"),
    ("INC-003", "cart-api-58d6b9c7f4-zt8vn"),
])
def test_serves_the_incident_it_was_started_for(with_toolbox, incident_id, pod):
    async def check(toolbox):
        evidence = await toolbox.call("infrastructure_analyst", "get_pod_status", {"namespace": "production", "pod_name": pod})
        assert evidence.result["pod_name"] == pod

    with_toolbox(incident_id, check)


def test_list_results_survive_the_round_trip(with_toolbox):
    async def check(toolbox):
        history = await toolbox.call("deployment_analyst", "get_deployment_history", {})
        empty = await toolbox.call("log_analyst", "get_pod_logs", {"service": "no-such-service"})
        return history.result, empty.result

    history, empty = with_toolbox("INC-001", check)
    assert [d["deployment_id"] for d in history] == ["dep-4809", "dep-4816", "dep-4817"]
    assert empty == []


def test_bad_arguments_raise_tool_call_failed(with_toolbox):
    async def check(toolbox):
        with pytest.raises(ToolCallFailed, match="isoformat"):
            await toolbox.call("log_analyst", "get_pod_logs", {"service": "payment-api", "start": "yesterday"})
        assert len(toolbox.ledger) == 0

    with_toolbox("INC-001", check)


def test_pod_filter_returns_only_that_pods_logs(with_toolbox):
    pod = "payment-api-7d89f6c5b4-q8x2m"

    async def check(toolbox):
        evidence = await toolbox.call("log_analyst", "get_pod_logs", {"service": "payment-api", "pod": pod})
        return evidence.result

    lines = with_toolbox("INC-001", check)
    assert lines and {line["pod"] for line in lines} == {pod}
