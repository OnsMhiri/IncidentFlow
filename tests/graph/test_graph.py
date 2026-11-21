"""The investigation graph with a stub team: fixed answers, no LLM, no network.

Covers the Day 3 checks: parallel specialists, the evidence request loop and
its limit, the review loop and its limit, invented ids caught by code, and a
rejection that makes the Investigator change its answer."""

import asyncio

from agents.evidence import EvidenceLedger
from agents.schemas import (
    Alert,
    EvidenceRequest,
    Finding,
    Hypothesis,
    InvestigatorOutput,
    ReviewerVerdict,
    SpecialistReport,
)
from graph.investigate import run_graph
from graph.state import MAX_EVIDENCE_REQUESTS, MAX_REVIEW_ROUNDS
from graph.workflow import build_graph
from mcp_server.tools import get_alert

ALERT = Alert.model_validate(get_alert("INC-001"))
TOOL = {"log_analyst": "get_pod_logs", "infrastructure_analyst": "get_pod_status", "deployment_analyst": "get_deployment_diff"}

CONFIG = Hypothesis(root_cause="dep-4816 removed PSP_API_URL", supporting_evidence_ids=["EV-001"], confidence="high")
NOTIFY = Hypothesis(root_cause="dep-4817 broke payment-api", supporting_evidence_ids=["EV-003"], confidence="medium")
ASK_DIFF = EvidenceRequest(specialist="deployment_analyst", question="What did dep-4816 change?", reason="timing fits")


def answer(*hypotheses, requests=(), ruled_out=()):
    return InvestigatorOutput(
        reasoning="stub", hypotheses=list(hypotheses), evidence_requests=list(requests),
        ruled_out=list(ruled_out), recommended_actions=["roll back dep-4816"],
    )


APPROVE = ReviewerVerdict(decision="approved")
REJECT = ReviewerVerdict(decision="rejected", objections=["dep-4817 came after the first crash"])


class StubTeam:
    """Specialists return one finding each; the Investigator and Reviewer play
    back the answers they are given, repeating the last one."""

    def __init__(self, investigator, reviewer, failing=()):
        self.ledger = EvidenceLedger()
        self._investigator, self._reviewer, self.failing = list(investigator), list(reviewer), set(failing)
        self.specialist_calls, self.investigator_calls, self.reviewer_calls = [], [], []

    async def specialist(self, agent, alert, request):
        self.specialist_calls.append((agent, request))
        await asyncio.sleep(0.01)  # let parallel specialists interleave
        if agent in self.failing:
            raise RuntimeError("model gave up")
        evidence = self.ledger.record(TOOL[agent], {}, agent, {"ok": True})
        finding = Finding(statement=f"{agent} saw something", evidence_ids=[evidence.id], relevance="related")
        return SpecialistReport(agent=agent, findings=[finding]), [evidence]

    async def investigator(self, alert, reports, follow_ups, evidence, previous, objections, requests_left):
        self.investigator_calls.append({"reports": reports, "follow_ups": follow_ups, "previous": previous,
                                        "objections": objections, "requests_left": requests_left})
        return self._investigator.pop(0) if len(self._investigator) > 1 else self._investigator[0]

    async def reviewer(self, alert, output, evidence):
        self.reviewer_calls.append(output)
        return self._reviewer.pop(0) if len(self._reviewer) > 1 else self._reviewer[0]


def run(team):
    steps = []
    report = asyncio.run(run_graph(build_graph(team), ALERT, lambda node, update: steps.append(node)))
    return report, steps


def test_happy_path_runs_specialists_in_parallel_then_approves():
    team = StubTeam([answer(CONFIG)], [APPROVE])
    report, steps = run(team)

    assert sorted(a for a, _ in team.specialist_calls) == ["deployment_analyst", "infrastructure_analyst", "log_analyst"]
    assert len(team.investigator_calls) == 1  # waits for all three, runs once
    assert len(team.investigator_calls[0]["reports"]) == 3
    assert steps[-3:] == ["investigator", "reviewer", "report"]
    assert report.review_status == "approved"
    assert report.review_rounds == 1
    assert report.root_cause == "dep-4816 removed PSP_API_URL"
    assert [e.id for e in report.evidence] == ["EV-001", "EV-002", "EV-003"]
    assert len(report.confirmed_facts) == 3


def test_evidence_request_goes_to_the_named_specialist_and_back():
    team = StubTeam([answer(requests=[ASK_DIFF]), answer(CONFIG)], [APPROVE])
    report, steps = run(team)

    follow_up = team.specialist_calls[3]
    assert follow_up == ("deployment_analyst", ASK_DIFF)
    assert steps[3:7] == ["investigator", "deployment_analyst", "investigator", "reviewer"]
    second = team.investigator_calls[1]
    assert second["follow_ups"][0].request == ASK_DIFF
    assert second["requests_left"] == MAX_EVIDENCE_REQUESTS - 1
    assert len(report.evidence) == 4
    assert report.review_status == "approved"


def test_evidence_requests_stop_at_the_limit():
    greedy = answer(CONFIG, requests=[ASK_DIFF, ASK_DIFF])  # always asks for two more
    team = StubTeam([greedy], [APPROVE])
    report, _ = run(team)

    follow_ups = [c for c in team.specialist_calls if c[1] is not None]
    assert len(follow_ups) == MAX_EVIDENCE_REQUESTS
    assert [c["requests_left"] for c in team.investigator_calls] == [3, 1, 0]
    assert team.reviewer_calls[0].evidence_requests == []  # trimmed by code
    assert report.review_status == "approved"


def test_review_loop_stops_after_three_rejections():
    team = StubTeam([answer(NOTIFY)], [REJECT])
    report, _ = run(team)

    assert len(team.reviewer_calls) == MAX_REVIEW_ROUNDS
    assert len(team.investigator_calls) == MAX_REVIEW_ROUNDS
    assert report.review_status == "unresolved"
    assert report.review_rounds == MAX_REVIEW_ROUNDS
    assert report.root_cause is None
    assert report.reviewer_objections == REJECT.objections


def test_rejection_reaches_the_investigator_who_changes_its_answer():
    team = StubTeam([answer(NOTIFY), answer(CONFIG)], [REJECT, APPROVE])
    report, _ = run(team)

    second = team.investigator_calls[1]
    assert second["objections"] == REJECT.objections
    assert second["previous"].hypotheses == [NOTIFY]
    assert report.review_status == "approved"
    assert report.review_rounds == 2
    assert report.root_cause == CONFIG.root_cause


def test_invented_evidence_id_is_rejected_by_code_without_the_reviewer_model():
    invented = Hypothesis(root_cause="dep-4816", supporting_evidence_ids=["EV-099"], confidence="high")
    team = StubTeam([answer(invented), answer(CONFIG)], [APPROVE])
    report, _ = run(team)

    assert len(team.reviewer_calls) == 1  # round 1 never reached the model
    assert "EV-099" in team.investigator_calls[1]["objections"][0]
    assert report.review_rounds == 2
    assert report.review_status == "approved"


def test_failed_specialist_does_not_stop_the_investigation():
    team = StubTeam([answer(CONFIG)], [APPROVE], failing={"log_analyst"})
    report, _ = run(team)

    assert len(team.investigator_calls[0]["reports"]) == 2
    assert report.review_status == "approved"


def test_ruled_out_falls_back_to_unrelated_findings():
    false_lead = Finding(statement="dep-4817 is another service", evidence_ids=["EV-001"], relevance="unrelated")
    team = StubTeam([answer(CONFIG, ruled_out=[false_lead])], [APPROVE])
    report, _ = run(team)
    assert report.ruled_out == [false_lead]
