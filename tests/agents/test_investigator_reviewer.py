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


def logs_evidence(incident_id="INC-001", service="payment-api", evidence_id="EV-001"):
    from mcp_server.tools import get_pod_logs

    lines = get_pod_logs(service, incident_id=incident_id)
    return lines, Evidence(id=evidence_id, tool="get_pod_logs", arguments={}, collected_by="log_analyst", result=lines)


def test_review_view_keeps_the_alerting_pod_and_warnings_and_summarises_healthy_info():
    from agents.reviewer import review_view

    lines, evidence = logs_evidence()
    pods = review_view([evidence], ALERT)[0]["result"]["pods"]
    shown = lambda pod: sum(row[2] for row in pods[pod]["lines"])  # row: first, last, count, level, message

    alerting = [l for l in lines if l["pod"] == ALERT.pod]
    assert shown(ALERT.pod) == len(alerting)  # every line of the alerting pod is accounted for
    assert "info_lines_summarised" not in pods[ALERT.pod]
    others = [l for l in lines if l["pod"] != ALERT.pod]
    kept = sum(shown(name) for name in pods if name != ALERT.pod)
    summarised = sum(p.get("info_lines_summarised", {}).get("count", 0) for p in pods.values())
    assert kept == sum(l["level"] != "INFO" for l in others)
    assert kept + summarised == len(others)


def test_review_view_shows_a_crash_loop_line_once_with_count_and_first_and_last_time():
    from agents.reviewer import review_view

    lines, evidence = logs_evidence()
    fatal = [l for l in lines if l["pod"] == ALERT.pod and l["level"] == "FATAL"]
    assert len(fatal) > 1  # the scenario is a crash loop
    rows = review_view([evidence], ALERT)[0]["result"]["pods"][ALERT.pod]["lines"]
    assert [r for r in rows if r[3] == "FATAL"] == [
        [fatal[0]["timestamp"], fatal[-1]["timestamp"], len(fatal), "FATAL", fatal[0]["message"]]
    ]


def diff(evidence_id, deployment_id, result):
    return Evidence(id=evidence_id, tool="get_deployment_diff", arguments={"deployment_id": deployment_id},
                    collected_by="deployment_analyst", result=result)


def test_review_view_does_not_repeat_a_result_it_already_showed():
    from agents.reviewer import review_view

    change = {"changes": [{"key": "PSP_API_URL", "after": None}]}
    view = review_view([diff("EV-001", "dep-4816", change), diff("EV-002", "dep-4817", {"changes": []}),
                        diff("EV-003", "dep-4816", change)], ALERT)
    assert view[0]["result"] == change and "result" in view[1]
    assert view[2] == {"id": "EV-003", "tool": "get_deployment_diff", "arguments": {"deployment_id": "dep-4816"},
                       "same_result_as": "EV-001"}


def test_review_view_over_budget_hides_only_results_the_investigator_did_not_cite():
    from agents.reviewer import HIDDEN, review_view, size

    big, small = {"text": "x" * 3000}, {"text": "y" * 100}
    evidence = [diff("EV-001", "a", big), diff("EV-002", "b", {"text": "z" * 2000}), diff("EV-003", "c", small),
                diff("EV-004", "a", big)]
    full = review_view(evidence, ALERT)
    assert all(v.get("result") != HIDDEN for v in full)  # no budget, nothing hidden

    # EV-004 is cited and repeats EV-001, so EV-001 must stay readable; EV-002 is the largest uncited.
    view = review_view(evidence, ALERT, cited={"EV-004"}, max_chars=size(full) - 1)
    assert [v.get("result") == HIDDEN for v in view] == [False, True, False, False]
    assert view[0]["result"] == big and view[3]["same_result_as"] == "EV-001"


@pytest.mark.parametrize("incident_id", ["INC-001", "INC-002", "INC-003"])
def test_reviewer_request_fits_the_groq_limit_with_every_tool_result_and_repeats(incident_id):
    """The request that failed for real: all the evidence, a follow-up that repeats
    two tool calls, and a long Investigator answer."""
    from agents.reviewer import HIDDEN, MAX_PROMPT_CHARS, build_messages
    from agents.schemas import Alert
    from mcp_server import tools

    alert = Alert.model_validate(tools.get_alert(incident_id))
    history = tools.get_deployment_history(incident_id=incident_id)
    calls = [("get_deployment_history", {}), ("get_pod_status", {"namespace": alert.namespace, "pod_name": alert.pod}),
             ("get_pod_logs", {"service": alert.service}), ("get_kubernetes_events", {"namespace": alert.namespace})]
    calls += [("get_deployment_diff", {"deployment_id": d["deployment_id"]}) for d in history]
    calls += [calls[0], calls[4]]
    evidence = [Evidence(id=f"EV-{n:03d}", tool=tool, arguments=args, collected_by="deployment_analyst",
                         result=getattr(tools, tool)(incident_id=incident_id, **args))
                for n, (tool, args) in enumerate(calls, start=1)]
    out = InvestigatorOutput.model_validate(output() | {"reasoning": "because " * 250})

    messages = build_messages(alert, out, evidence)
    assert sum(len(m["content"]) for m in messages) <= MAX_PROMPT_CHARS
    assert HIDDEN not in messages[1]["content"]  # and nothing had to be hidden to get there
