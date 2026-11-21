"""Shared formats: the alert, the evidence ledger, what each agent returns,
and the final report. Agree on these before building anything else."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

EvidenceId = Annotated[str, Field(pattern=r"^EV-\d{3}$")]

Specialist = Literal["log_analyst", "infrastructure_analyst", "deployment_analyst"]

ToolName = Literal[
    "get_pod_logs",
    "get_pod_status",
    "get_kubernetes_events",
    "get_deployment_history",
    "get_deployment_diff",
]


class Alert(BaseModel):
    """What n8n sends to POST /api/incidents/investigate."""

    incident_id: str
    service: str
    namespace: str
    pod: str
    alert: str
    severity: str
    fired_at: datetime


class Evidence(BaseModel):
    """One tool result. The id is assigned by our code, never by the model."""

    id: EvidenceId
    tool: ToolName
    arguments: dict[str, Any]
    collected_by: Specialist
    result: Any


class Finding(BaseModel):
    """A fact. It must point to at least one piece of evidence."""

    statement: str
    evidence_ids: list[EvidenceId] = Field(min_length=1)
    relevance: Literal["related", "unrelated", "unclear"]


class SpecialistReport(BaseModel):
    agent: Specialist
    findings: list[Finding]
    missing_information: list[str] = []


class Hypothesis(BaseModel):
    """A guess about the root cause, kept separate from facts."""

    root_cause: str
    supporting_evidence_ids: list[EvidenceId] = Field(min_length=1)
    contradicting_evidence_ids: list[EvidenceId] = []
    confidence: Literal["low", "medium", "high"]


class EvidenceRequest(BaseModel):
    """The Investigator asking one specialist for one targeted check."""

    specialist: Specialist
    question: str
    reason: str


class InvestigatorOutput(BaseModel):
    """If evidence_requests is not empty, the graph routes back to the
    specialists. Otherwise it goes to the Reviewer."""

    reasoning: str
    hypotheses: list[Hypothesis]
    ruled_out: list[Finding] = []
    evidence_requests: list[EvidenceRequest] = []
    recommended_actions: list[str] = []


class ReviewerVerdict(BaseModel):
    decision: Literal["approved", "rejected"]
    objections: list[str] = []

    @model_validator(mode="after")
    def rejection_needs_an_objection(self):
        if self.decision == "rejected" and not self.objections:
            raise ValueError("a rejection must state at least one objection")
        return self


class IncidentReport(BaseModel):
    """What the API returns to n8n. review_status is the Reviewer's outcome;
    the human approve/reject decision is tracked by n8n, not here."""

    incident_id: str
    service: str
    namespace: str
    severity: str
    review_status: Literal["approved", "unresolved"]
    review_rounds: int
    root_cause: str | None
    confirmed_facts: list[Finding]
    hypotheses: list[Hypothesis]
    ruled_out: list[Finding] = []
    recommended_actions: list[str] = []
    evidence: list[Evidence]
    # The Reviewer's last objections; filled when review_status is "unresolved".
    reviewer_objections: list[str] = []
