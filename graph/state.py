"""The shared investigation state that every graph node reads and updates.

Lists marked with `add` are appended to, never replaced, so the three
specialists can run in parallel without overwriting each other."""

from __future__ import annotations

from operator import add
from typing import Annotated, TypedDict

from pydantic import BaseModel

from agents.schemas import (
    Alert,
    Evidence,
    EvidenceRequest,
    IncidentReport,
    InvestigatorOutput,
    ReviewerVerdict,
    SpecialistReport,
)

MAX_EVIDENCE_REQUESTS = 3  # per investigation, so the evidence loop always ends
MAX_REVIEW_ROUNDS = 3      # after this many rejections the report is "unresolved"


class FollowUp(BaseModel):
    """One Investigator request and the specialist's answer to it."""

    request: EvidenceRequest
    report: SpecialistReport


class InvestigationState(TypedDict, total=False):
    alert: Alert
    reports: Annotated[list[SpecialistReport], add]   # first round, one per specialist
    follow_ups: Annotated[list[FollowUp], add]        # answers to evidence requests
    evidence: Annotated[list[Evidence], add]          # the evidence ledger, in order
    failures: Annotated[list[str], add]               # specialists that could not report
    investigator: InvestigatorOutput                  # latest Investigator answer
    requests_used: int
    verdict: ReviewerVerdict                          # latest Reviewer verdict
    objections: list[str]                             # open objections for the Investigator
    review_rounds: int
    report: IncidentReport


class SpecialistTask(TypedDict, total=False):
    """What a specialist node receives: the whole state on the first round,
    or just the alert and one request when the Investigator asks for more."""

    alert: Alert
    request: EvidenceRequest
