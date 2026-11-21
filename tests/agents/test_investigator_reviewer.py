"""Investigator and Reviewer with a fake Groq client. No network needed."""

import asyncio
import json

import pytest

from agents.investigator import check_output, run_investigator
from agents.llm import AgentFailed
from agents.reviewer import code_objections, run_reviewer
from agents.schemas import Evidence, EvidenceRequest, Finding, InvestigatorOutput, SpecialistReport
from tests.agents.test_specialists import ALERT, FakeGroq, call, finding, reply, report

REPORTS = [SpecialistReport(agent="log_analyst", findings=[
    Finding(statement="FATAL PSP_API_URL is not set", evidence_ids=["EV-001"], relevance="related")])]


def output(ids=("EV-001",), requests=()):
    return {
        "reasoning": "the variable is missing",
        "hypotheses": [{"root_cause": "PSP_API_URL removed", "supporting_evidence_ids": list(ids), "confidence": "high"}],
        "evidence_requests": list(requests),
    }


def investigate(client, requests_left=3, objections=None):
    return asyncio.run(run_investigator(
        ALERT, REPORTS, [], {"EV-001"}, client, "fake", objections=objections, requests_left=requests_left))


def test_investigator_sees_findings_and_returns_output():
    client = FakeGroq(reply(json.dumps(output())))
    result = investigate(client)
    assert result.hypotheses[0].root_cause == "PSP_API_URL removed"
    prompt = client.requests[0]["messages"][1]["content"]
    assert "FATAL PSP_API_URL is not set" in prompt
    assert client.requests[0]["response_format"] == {"type": "json_object"}


def test_investigator_invented_id_is_sent_back():
    client = FakeGroq(reply(json.dumps(output(ids=["EV-077"]))), reply(json.dumps(output())))
    result = investigate(client)
    assert result.hypotheses[0].supporting_evidence_ids == ["EV-001"]
    assert "EV-077" in client.requests[1]["messages"][-1]["content"]


def test_investigator_gets_the_reviewer_objections():
    client = FakeGroq(reply(json.dumps(output())))
    investigate(client, objections=["timeline does not fit"])
    assert "timeline does not fit" in client.requests[0]["messages"][1]["content"]


def test_investigator_gives_up_after_three_bad_answers():
    with pytest.raises(AgentFailed):
        investigate(FakeGroq(reply("{}"), reply("no"), reply("{}")))


def test_check_output_rules():
    ask = {"specialist": "deployment_analyst", "question": "diff of dep-4816?", "reason": "timing"}
    out = InvestigatorOutput.model_validate(output(requests=[ask]))
    assert check_output(out, {"EV-001"}, requests_left=1) == []
    assert "no evidence requests left" in check_output(out, {"EV-001"}, requests_left=0)[0]
    empty = InvestigatorOutput(reasoning="?", hypotheses=[])
    assert "at least one hypothesis" in check_output(empty, set(), 3)[0]


def test_code_objections_catch_invented_ids_and_missing_hypothesis():
    out = InvestigatorOutput.model_validate(output(ids=["EV-001", "EV-009"]))
    assert "EV-009" in code_objections(out, {"EV-001"})[0]
    assert code_objections(out, {"EV-001", "EV-009"}) == []
    assert code_objections(InvestigatorOutput(reasoning="?", hypotheses=[]), set()) == ["No root-cause hypothesis was given."]


def test_reviewer_reads_the_raw_evidence():
    evidence = [Evidence(id="EV-001", tool="get_pod_logs", arguments={}, collected_by="log_analyst",
                         result=[{"message": "config: required environment variable PSP_API_URL is not set"}])]
    client = FakeGroq(reply(json.dumps({"decision": "rejected"})),  # a rejection without objections is invalid
                      reply(json.dumps({"decision": "rejected", "objections": ["timeline not checked"]})))
    out = InvestigatorOutput.model_validate(output())
    verdict = asyncio.run(run_reviewer(ALERT, out, evidence, client, "fake"))
    assert verdict.objections == ["timeline not checked"]
    assert "required environment variable PSP_API_URL" in client.requests[0]["messages"][1]["content"]


def test_follow_up_question_reaches_the_specialist():
    request = EvidenceRequest(specialist="deployment_analyst", question="What did dep-4816 change?", reason="timing")
    client = FakeGroq(
        reply(tool_calls=[call("get_deployment_diff", {"deployment_id": "dep-4816"})]),
        reply("done"),
        report(finding("dep-4816 removed PSP_API_URL", ["EV-001"])),
    )

    async def go():
        from agents.specialists import run_specialist
        from agents.toolbox import IncidentToolbox
        async with IncidentToolbox("INC-001") as toolbox:
            return await run_specialist("deployment_analyst", ALERT, toolbox, client, "fake", request=request)

    result = asyncio.run(go())
    assert result.findings[0].evidence_ids == ["EV-001"]
    assert "What did dep-4816 change?" in client.requests[0]["messages"][1]["content"]


def test_review_view_keeps_the_alerting_pod_and_warnings_and_summarises_healthy_info():
    from agents.reviewer import review_view
    from mcp_server.tools import get_pod_logs

    lines = get_pod_logs("payment-api", incident_id="INC-001")
    evidence = [Evidence(id="EV-001", tool="get_pod_logs", arguments={}, collected_by="log_analyst", result=lines)]
    pods = review_view(evidence, ALERT)[0]["result"]["pods"]

    alerting = [l for l in lines if l["pod"] == ALERT.pod]
    assert len(pods[ALERT.pod]["lines"]) == len(alerting)
    assert "info_lines_summarised" not in pods[ALERT.pod]
    others = [l for l in lines if l["pod"] != ALERT.pod]
    kept = sum(len(p["lines"]) for name, p in pods.items() if name != ALERT.pod)
    summarised = sum(p.get("info_lines_summarised", {}).get("count", 0) for p in pods.values())
    assert kept == sum(l["level"] != "INFO" for l in others)
    assert kept + summarised == len(others)
