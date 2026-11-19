"""The specialist loop, with a fake Groq client and the real MCP server.
No network and no API key needed."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from agents.schemas import Alert
from agents.specialists import SpecialistFailed, run_specialist
from agents.toolbox import IncidentToolbox
from mcp_server.tools import get_alert

ALERT = Alert.model_validate(get_alert("INC-001"))


def reply(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


def call(name, arguments, call_id="call_1"):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(arguments)))


class FakeGroq:
    """Plays back replies in order and remembers what it was sent."""

    def __init__(self, *replies):
        self._replies = iter(replies)
        self.requests = []

        async def create(**kwargs):
            self.requests.append({**kwargs, "messages": list(kwargs["messages"])})  # snapshot: the list keeps growing
            return next(self._replies)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def report(*findings, missing=()):
    return reply(json.dumps({"findings": list(findings), "missing_information": list(missing)}))


def finding(statement, ids, relevance="related"):
    return {"statement": statement, "evidence_ids": ids, "relevance": relevance}


def run(agent, client, incident_id="INC-001", alert=ALERT):
    async def go():
        async with IncidentToolbox(incident_id) as toolbox:
            result = await run_specialist(agent, alert, toolbox, client, model="fake")
            return result, toolbox.ledger

    return asyncio.run(go())


def test_deployment_analyst_full_loop():
    client = FakeGroq(
        reply(tool_calls=[call("get_deployment_history", {})]),
        reply(tool_calls=[call("get_deployment_diff", {"deployment_id": "dep-4816"}, "c2"),
                          call("get_deployment_diff", {"deployment_id": "dep-4817"}, "c3")]),
        reply("done"),
        report(finding("dep-4816 removed PSP_API_URL", ["EV-002"]),
               finding("dep-4817 only touched notification-service", ["EV-001", "EV-003"], "unrelated")),
    )
    result, ledger = run("deployment_analyst", client)

    assert result.agent == "deployment_analyst"
    assert [f.relevance for f in result.findings] == ["related", "unrelated"]
    assert ledger.ids("deployment_analyst") == {"EV-001", "EV-002", "EV-003"}
    offered = [t["function"]["name"] for t in client.requests[0]["tools"]]
    assert offered == ["get_deployment_history", "get_deployment_diff"]
    assert client.requests[-1]["response_format"] == {"type": "json_object"}


def test_tool_results_reach_the_model_with_their_evidence_id():
    client = FakeGroq(
        reply(tool_calls=[call("get_pod_status", {"namespace": "production", "pod_name": ALERT.pod})]),
        reply("done"),
        report(finding("exit code 1, reason Error", ["EV-001"])),
    )
    run("infrastructure_analyst", client)
    tool_message = next(m for m in client.requests[1]["messages"] if m["role"] == "tool")
    payload = json.loads(tool_message["content"])
    assert payload["evidence_id"] == "EV-001"
    assert payload["result"]["last_termination"]["exit_code"] == 1


def test_forbidden_tool_is_refused_and_not_recorded():
    client = FakeGroq(
        reply(tool_calls=[call("get_deployment_diff", {"deployment_id": "dep-4816"})]),
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api"}, "c2")]),
        reply("done"),
        report(finding("PSP_API_URL is not set", ["EV-001"])),
    )
    _, ledger = run("log_analyst", client)
    refused = client.requests[1]["messages"][-1]
    assert refused["role"] == "tool" and "may not call get_deployment_diff" in refused["content"]
    assert [e.tool for e in ledger.items] == ["get_pod_logs"]


def test_invented_evidence_id_is_sent_back_and_corrected():
    client = FakeGroq(
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api"})]),
        reply("done"),
        report(finding("PSP_API_URL is not set", ["EV-042"])),
        report(finding("PSP_API_URL is not set", ["EV-001"])),
    )
    result, _ = run("log_analyst", client)
    assert result.findings[0].evidence_ids == ["EV-001"]
    assert "EV-042" in client.requests[-1]["messages"][-1]["content"]


def test_gives_up_after_three_invalid_reports():
    client = FakeGroq(
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api"})]),
        reply("done"),
        reply("{}"), report(), reply("not json"),
    )
    with pytest.raises(SpecialistFailed, match="valid report"):
        run("log_analyst", client)


def test_answer_without_any_tool_call_fails():
    with pytest.raises(SpecialistFailed, match="never called a tool"):
        run("log_analyst", FakeGroq(reply("It is the config")))


def test_bad_tool_arguments_go_back_to_the_model():
    client = FakeGroq(
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api", "start": "yesterday"})]),
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api"}, "c2")]),
        reply("done"),
        report(finding("PSP_API_URL is not set", ["EV-001"])),
    )
    _, ledger = run("log_analyst", client)
    assert "Error" in client.requests[1]["messages"][-1]["content"]
    assert len(ledger) == 1


def test_rate_limit_is_announced_and_retried(monkeypatch):
    import httpx
    from groq import RateLimitError

    import agents.specialists as specialists

    async def no_sleep(_):
        return None

    monkeypatch.setattr(specialists.asyncio, "sleep", no_sleep)
    limited = RateLimitError(
        "rate limited",
        response=httpx.Response(429, headers={"retry-after": "12"}, request=httpx.Request("POST", "https://api.groq.com")),
        body=None,
    )
    replies = iter([
        limited,
        reply(tool_calls=[call("get_pod_logs", {"service": "payment-api"})]),
        reply("done"),
        report(finding("PSP_API_URL is not set", ["EV-001"])),
    ])

    async def create(**_):
        item = next(replies)
        if isinstance(item, Exception):
            raise item
        return item

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    messages = []

    async def go():
        async with IncidentToolbox("INC-001") as toolbox:
            return await run_specialist("log_analyst", ALERT, toolbox, client, model="fake", log=messages.append)

    result = asyncio.run(go())
    assert result.findings[0].evidence_ids == ["EV-001"]
    assert any("rate limit" in m and "12s" in m for m in messages)
