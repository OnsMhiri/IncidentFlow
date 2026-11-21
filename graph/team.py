"""The agents the graph calls. `Team` is the interface; `LiveTeam` uses Groq
and the MCP toolbox. Tests pass a stub team with fixed answers instead."""

from __future__ import annotations

from typing import Protocol

from groq import AsyncGroq

from agents.investigator import run_investigator
from agents.llm import Log
from agents.reviewer import run_reviewer
from agents.schemas import (
    Alert,
    Evidence,
    EvidenceRequest,
    InvestigatorOutput,
    ReviewerVerdict,
    Specialist,
    SpecialistReport,
)
from agents.specialists import run_specialist
from agents.toolbox import IncidentToolbox
from graph.state import FollowUp


class Team(Protocol):
    async def specialist(
        self, agent: Specialist, alert: Alert, request: EvidenceRequest | None
    ) -> tuple[SpecialistReport, list[Evidence]]:
        """Run one specialist; return its report and the evidence it collected.
        Raises an exception if it cannot report."""

    async def investigator(
        self,
        alert: Alert,
        reports: list[SpecialistReport],
        follow_ups: list[FollowUp],
        evidence: list[Evidence],
        previous: InvestigatorOutput | None,
        objections: list[str],
        requests_left: int,
    ) -> InvestigatorOutput: ...

    async def reviewer(self, alert: Alert, output: InvestigatorOutput, evidence: list[Evidence]) -> ReviewerVerdict: ...


class LiveTeam:
    def __init__(self, toolbox: IncidentToolbox, client: AsyncGroq, model: str, log: Log = lambda _: None) -> None:
        self.toolbox = toolbox
        self.client = client
        self.model = model
        self.log = log

    async def specialist(self, agent, alert, request):
        first = len(self.toolbox.ledger)
        report = await run_specialist(agent, alert, self.toolbox, self.client, self.model, self.log, request)
        # Other specialists may record evidence at the same time: keep only this agent's.
        new = [e for e in self.toolbox.ledger.items[first:] if e.collected_by == agent]
        return report, new

    async def investigator(self, alert, reports, follow_ups, evidence, previous, objections, requests_left):
        return await run_investigator(
            alert, reports, [(f.request, f.report) for f in follow_ups], {e.id for e in evidence},
            self.client, self.model, self.log, previous, objections, requests_left,
        )

    async def reviewer(self, alert, output, evidence):
        return await run_reviewer(alert, output, evidence, self.client, self.model, self.log)
