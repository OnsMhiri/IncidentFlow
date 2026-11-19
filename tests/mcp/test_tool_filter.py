"""The tool filter (ALLOWED_TOOLS in agents/toolbox.py).

The guard at the door: each agent gets only its own tools."""

import pytest

from agents.toolbox import ALLOWED_TOOLS, ToolNotAllowed

from conftest import FIVE_TOOLS


def test_each_tool_belongs_to_exactly_one_agent():
    owners = [tool for tools in ALLOWED_TOOLS.values() for tool in tools]
    assert sorted(owners) == sorted(FIVE_TOOLS)


@pytest.mark.parametrize("agent", list(ALLOWED_TOOLS))
def test_agent_only_receives_its_own_tools(with_toolbox, agent):
    async def check(toolbox):
        return [t["function"]["name"] for t in toolbox.tools_for(agent)]

    assert with_toolbox("INC-001", check) == list(ALLOWED_TOOLS[agent])


@pytest.mark.parametrize("agent, forbidden", [
    ("log_analyst", "get_deployment_diff"),
    ("infrastructure_analyst", "get_pod_logs"),
    ("deployment_analyst", "get_pod_status"),
])
def test_agent_cannot_call_another_agents_tool(with_toolbox, agent, forbidden):
    async def check(toolbox):
        with pytest.raises(ToolNotAllowed):
            await toolbox.call(agent, forbidden, {})
        assert len(toolbox.ledger) == 0

    with_toolbox("INC-001", check)
