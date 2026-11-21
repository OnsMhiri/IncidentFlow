"""The LangGraph investigation graph.

    START ──┬─> log_analyst ────────────┐
            ├─> infrastructure_analyst ─┼─> investigator ──(evidence requests?)──> named specialist(s) ─> investigator
            └─> deployment_analyst ─────┘        │
                                                 └─(no requests)─> reviewer ──approved──────────────> report ─> END
                                                                      │  rejected, < 3 rounds ─> investigator
                                                                      └─ rejected 3 times ─> report (unresolved)
"""

from __future__ import annotations

from typing import get_args

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from agents.llm import Log
from agents.reviewer import code_objections
from agents.schemas import IncidentReport, ReviewerVerdict, Specialist, SpecialistReport
from graph.state import (
    MAX_EVIDENCE_REQUESTS,
    MAX_REVIEW_ROUNDS,
    FollowUp,
    InvestigationState,
    SpecialistTask,
)
from graph.team import Team

SPECIALISTS: tuple[Specialist, ...] = get_args(Specialist)


def build_graph(team: Team, log: Log = lambda _: None):
    def specialist_node(agent: Specialist):
        async def node(task: SpecialistTask) -> dict:
            alert, request = task["alert"], task.get("request")
            label = f"{agent} (request: {request.question})" if request else agent
            log(f"-> {label}")
            try:
                report, evidence = await team.specialist(agent, alert, request)
            except Exception as exc:  # one failed specialist must not stop the investigation
                log(f"   {agent} failed: {exc}")
                return {"failures": [f"{agent}: {exc}"]}
            if request is not None:
                return {"follow_ups": [FollowUp(request=request, report=report)], "evidence": evidence}
            return {"reports": [report], "evidence": evidence}

        return node

    async def investigator(state: InvestigationState) -> dict:
        used = state.get("requests_used", 0)
        left = MAX_EVIDENCE_REQUESTS - used
        log(f"-> investigator (evidence requests left: {left}, open objections: {len(state.get('objections', []))})")
        output = await team.investigator(
            state["alert"],
            state.get("reports", []),
            state.get("follow_ups", []),
            state.get("evidence", []),
            state.get("investigator"),
            state.get("objections", []),
            left,
        )
        # The budget is enforced here, whatever the model asked for.
        allowed = output.evidence_requests[: max(left, 0)]
        if len(allowed) < len(output.evidence_requests):
            log(f"   dropped {len(output.evidence_requests) - len(allowed)} evidence request(s): budget used up")
        output = output.model_copy(update={"evidence_requests": allowed})
        return {"investigator": output, "requests_used": used + len(allowed)}

    def after_investigator(state: InvestigationState):
        requests = state["investigator"].evidence_requests
        if requests:
            return [Send(r.specialist, {"alert": state["alert"], "request": r}) for r in requests]
        return "reviewer"

    async def reviewer(state: InvestigationState) -> dict:
        rounds = state.get("review_rounds", 0) + 1
        output, evidence = state["investigator"], state.get("evidence", [])
        log(f"-> reviewer (round {rounds} of {MAX_REVIEW_ROUNDS})")
        objections = code_objections(output, {e.id for e in evidence})
        if objections:  # caught by code, no model needed
            log("   rejected by code checks")
            verdict = ReviewerVerdict(decision="rejected", objections=objections)
        else:
            verdict = await team.reviewer(state["alert"], output, evidence)
        log(f"   {verdict.decision}" + "".join(f"\n   - {o}" for o in verdict.objections))
        return {
            "verdict": verdict,
            "review_rounds": rounds,
            "objections": verdict.objections if verdict.decision == "rejected" else [],
        }

    def after_reviewer(state: InvestigationState) -> str:
        if state["verdict"].decision == "approved" or state["review_rounds"] >= MAX_REVIEW_ROUNDS:
            return "report"
        return "investigator"

    def report(state: InvestigationState) -> dict:
        log("-> report")
        return {"report": build_report(state)}

    graph = StateGraph(InvestigationState)
    for agent in SPECIALISTS:
        graph.add_node(agent, specialist_node(agent))
        graph.add_edge(START, agent)
        graph.add_edge(agent, "investigator")
    graph.add_node("investigator", investigator)
    graph.add_node("reviewer", reviewer)
    graph.add_node("report", report)
    graph.add_conditional_edges("investigator", after_investigator, [*SPECIALISTS, "reviewer"])
    graph.add_conditional_edges("reviewer", after_reviewer, ["investigator", "report"])
    graph.add_edge("report", END)
    return graph.compile()


def build_report(state: InvestigationState) -> IncidentReport:
    alert, output, verdict = state["alert"], state["investigator"], state["verdict"]
    approved = verdict.decision == "approved"
    all_reports: list[SpecialistReport] = state.get("reports", []) + [f.report for f in state.get("follow_ups", [])]
    findings = [f for r in all_reports for f in r.findings]
    evidence = state.get("evidence", [])
    return IncidentReport(
        incident_id=alert.incident_id,
        service=alert.service,
        namespace=alert.namespace,
        severity=alert.severity,
        review_status="approved" if approved else "unresolved",
        review_rounds=state["review_rounds"],
        root_cause=output.hypotheses[0].root_cause if approved and output.hypotheses else None,
        confirmed_facts=[f for f in findings if f.relevance == "related"],
        hypotheses=output.hypotheses,
        ruled_out=output.ruled_out or [f for f in findings if f.relevance == "unrelated"],
        recommended_actions=output.recommended_actions,
        evidence=sorted(evidence, key=lambda e: e.id),
        reviewer_objections=[] if approved else verdict.objections,
    )
