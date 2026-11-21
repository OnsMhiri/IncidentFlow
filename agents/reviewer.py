"""The Reviewer: an independent check before anything is reported.

It reads the Investigator's reasoning AND the raw evidence ledger, so it can
see what the evidence really says, not only what the Investigator claims.

Two layers:
1. `code_objections`: plain Python. Invented evidence ids or no hypothesis
   means rejection, without asking the model.
2. `run_reviewer`: the LLM goes through a checklist and approves or rejects."""

from __future__ import annotations

import json

from groq import AsyncGroq

from agents.investigator import cited_ids
from agents.llm import DEFAULT_MODEL, Log, ask_json, schema_of
from agents.schemas import Alert, Evidence, InvestigatorOutput, ReviewerVerdict

INSTRUCTIONS = """You are the Reviewer in an incident investigation team. You are independent from the Investigator: your job is to stop a wrong or unsupported diagnosis before it reaches a human. Be strict but fair: approve a diagnosis that passes every check, even if you would word it differently.

You receive the alert, the full evidence ledger (tool results, each with an id), and the Investigator's answer.
Lists are shown as columns plus rows. Logs are grouped by pod: the alerting pod and every WARN/ERROR/FATAL line are shown in full; routine INFO lines of other pods are summarised as a count with the first and last time and one example.

Checklist. Read the cited evidence yourself; do not trust the Investigator's summary.
1. Support: the most likely hypothesis is backed by the evidence it cites. Each cited id says what the Investigator claims it says.
2. Timeline: the proposed cause happened BEFORE the first symptom. Compare the exact timestamps in the evidence.
3. Symptom: the cause explains the exact failure (error message, exit code, which pods fail and which stay healthy).
4. False leads: other suspicious items visible in the evidence (other deployments, warnings, probe failures, resource limits, image changes) are ruled out with a reason, or clearly irrelevant.
5. Confidence: the stated confidence matches the evidence.
6. Actions: the recommended actions address the cause and are safe for a human to run.

Approve only if every check passes. If any fails, reject, and write one objection per problem: name the check, the evidence id, and what is wrong or missing, so the Investigator can fix it.
Answer with one JSON object only, matching this JSON schema:
{schema}"""


def compact(result):
    """Lists of same-shaped records (events, history) become one header plus rows,
    so keys are not repeated on every line. Nothing is dropped."""
    if isinstance(result, list) and result and all(isinstance(r, dict) for r in result):
        columns = list(dict.fromkeys(k for r in result for k in r))
        return {"columns": columns, "rows": [[r.get(c) for c in columns] for r in result]}
    return result


def compact_logs(lines: list[dict], alert_pod: str) -> dict:
    """Logs grouped by pod. Routine INFO lines of other pods are summarised:
    they only show that those pods are healthy, and they cost most of the tokens."""
    by_pod: dict[str, list[dict]] = {}
    for line in lines:
        by_pod.setdefault(line.get("pod", "?"), []).append(line)
    pods = {}
    for pod, pod_lines in by_pod.items():
        keep = [l for l in pod_lines if pod == alert_pod or l.get("level") != "INFO"]
        info = [l for l in pod_lines if l not in keep]
        entry: dict = {"lines": [[l.get("timestamp"), l.get("level"), l.get("message")] for l in keep]}
        if info:
            entry["info_lines_summarised"] = {
                "count": len(info), "first": info[0].get("timestamp"), "last": info[-1].get("timestamp"),
                "example": info[0].get("message"),
            }
        pods[pod] = entry
    return {"columns": ["timestamp", "level", "message"], "pods": pods}


def review_view(evidence: list[Evidence], alert: Alert) -> list[dict]:
    """The ledger as the Reviewer sees it. Groq's free tier allows 8000 tokens
    per minute, and one request may not exceed that, so the evidence is compacted."""
    view = []
    for e in evidence:
        if e.tool == "get_pod_logs" and isinstance(e.result, list):
            result = compact_logs(e.result, alert.pod)
        else:
            result = compact(e.result)
        view.append({"id": e.id, "tool": e.tool, "arguments": e.arguments, "result": result})
    return view


def code_objections(output: InvestigatorOutput, evidence_ids: set[str]) -> list[str]:
    """Checks that need no model. Any objection here is a rejection."""
    objections = []
    unknown = sorted(set(cited_ids(output)) - evidence_ids)
    if unknown:
        objections.append(f"Cited evidence ids do not exist in the ledger: {', '.join(unknown)}. Cite only real evidence.")
    if not output.hypotheses:
        objections.append("No root-cause hypothesis was given.")
    return objections


async def run_reviewer(
    alert: Alert,
    output: InvestigatorOutput,
    evidence: list[Evidence],
    client: AsyncGroq,
    model: str = DEFAULT_MODEL,
    log: Log = lambda _: None,
) -> ReviewerVerdict:
    messages = [
        {"role": "system", "content": INSTRUCTIONS.format(schema=schema_of(ReviewerVerdict))},
        {"role": "user", "content": "\n\n".join([
            "Alert:\n" + alert.model_dump_json(indent=1),
            "Evidence ledger:\n" + json.dumps(review_view(evidence, alert), separators=(",", ":"), default=str),
            "Investigator's answer:\n" + output.model_dump_json(exclude={"evidence_requests"}),
        ])},
    ]
    return await ask_json(client, model, messages, ReviewerVerdict, label="reviewer", log=log)
