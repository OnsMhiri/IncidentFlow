"""The Investigator: the lead of the incident team.

It reads the specialists' findings (never the raw tool results), proposes
root-cause hypotheses, rules out false leads, and asks a specialist for one
targeted check when a key fact is missing. After a Reviewer rejection it
gets the objections and must answer them."""

from __future__ import annotations

import json
from typing import Any

from groq import AsyncGroq

from agents.llm import DEFAULT_MODEL, Log, ask_json, schema_of
from agents.schemas import Alert, EvidenceRequest, InvestigatorOutput, SpecialistReport
from agents.toolbox import ALLOWED_TOOLS

INSTRUCTIONS = """You are the Investigator, the lead of an incident investigation team for a Kubernetes cluster.
Three specialists collected evidence with read-only tools and reported findings. You do not call tools and you do not see raw data: you reason over the findings.

Specialists and what they can check:
{specialists}

Your job:
1. Build root-cause hypotheses from the findings. Each hypothesis cites the evidence ids of the findings that support it, and of any that contradict it.
2. Check the timeline: a cause must happen BEFORE the first symptom. Something that happened after the problem started cannot be its cause.
3. Check that the cause explains the exact symptom (error message, exit code, which pod fails and which pods stay healthy).
4. Rule out false leads explicitly in ruled_out: other deployments, warnings that also appear on healthy pods, events about other workloads, resource limits that did not change. Each ruled-out item is a finding whose statement says why it is not the cause, with evidence ids.
5. Recommend actions a human can take safely (roll back, restore a value, fix forward). Never act on the cluster yourself.

When to ask for more evidence instead of guessing:
- Your best hypothesis depends on a fact no finding states exactly (for example: a deployment happened just before the crash, but no finding says which field it changed and to what).
- Two findings contradict each other.
- A false lead cannot be ruled out with the findings you have.
Ask the one specialist whose tools can answer, with a precise question (ids, names, time windows). Do not ask for something a finding already answers. You have {requests_left} evidence request(s) left; with 0 left, evidence_requests must be empty.

Confidence: "high" only when evidence directly links the cause to the symptom and the timeline fits; "medium" when the link is strong but one step is inferred; "low" otherwise.
Cite only evidence ids that appear in the findings below. Separate facts (findings) from guesses (hypotheses)."""

ANSWER_FORMAT = """Answer with one JSON object only, matching this JSON schema:
{schema}
List hypotheses from most to least likely. If you ask for evidence, you may leave hypotheses empty or give your current best guesses."""


def _findings_text(reports: list[SpecialistReport]) -> str:
    return json.dumps([r.model_dump() for r in reports], indent=1)


def build_messages(
    alert: Alert,
    reports: list[SpecialistReport],
    follow_ups: list[tuple[EvidenceRequest, SpecialistReport]],
    previous: InvestigatorOutput | None,
    objections: list[str],
    requests_left: int,
) -> list[dict[str, Any]]:
    specialists = "\n".join(f"- {agent}: {', '.join(tools)}" for agent, tools in ALLOWED_TOOLS.items())
    parts = [
        "Alert:\n" + alert.model_dump_json(indent=1),
        "Specialist reports:\n" + _findings_text(reports),
    ]
    if follow_ups:
        answered = [
            {"request": req.model_dump(), "answer": rep.model_dump()} for req, rep in follow_ups
        ]
        parts.append("Answers to your evidence requests:\n" + json.dumps(answered, indent=1))
    if previous is not None:
        parts.append("Your previous answer:\n" + previous.model_dump_json(indent=1))
    if objections:
        parts.append(
            "The Reviewer REJECTED your previous diagnosis with these objections. Address every one: "
            "fix the claim, cite better evidence, ask for evidence, or lower your confidence.\n"
            + "\n".join(f"- {o}" for o in objections)
        )
    parts.append(ANSWER_FORMAT.format(schema=schema_of(InvestigatorOutput)))
    return [
        {"role": "system", "content": INSTRUCTIONS.format(specialists=specialists, requests_left=requests_left)},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def cited_ids(output: InvestigatorOutput) -> list[str]:
    ids = [i for h in output.hypotheses for i in h.supporting_evidence_ids + h.contradicting_evidence_ids]
    return ids + [i for f in output.ruled_out for i in f.evidence_ids]


def check_output(output: InvestigatorOutput, ledger_ids: set[str], requests_left: int) -> list[str]:
    """Problems code can find without an LLM."""
    problems = []
    unknown = sorted(set(cited_ids(output)) - ledger_ids)
    if unknown:
        problems.append(f"these evidence ids do not exist: {unknown}. Cite only ids from the findings")
    if not output.hypotheses and not output.evidence_requests:
        problems.append("give at least one hypothesis, or ask for evidence")
    if requests_left == 0 and output.evidence_requests:
        problems.append("you have no evidence requests left: evidence_requests must be empty")
    return problems


async def run_investigator(
    alert: Alert,
    reports: list[SpecialistReport],
    follow_ups: list[tuple[EvidenceRequest, SpecialistReport]],
    evidence_ids: set[str],
    client: AsyncGroq,
    model: str = DEFAULT_MODEL,
    log: Log = lambda _: None,
    previous: InvestigatorOutput | None = None,
    objections: list[str] | None = None,
    requests_left: int = 0,
) -> InvestigatorOutput:
    messages = build_messages(alert, reports, follow_ups, previous, objections or [], requests_left)
    return await ask_json(
        client, model, messages, InvestigatorOutput,
        check=lambda out: check_output(out, evidence_ids, requests_left),
        label="investigator", log=log,
    )
