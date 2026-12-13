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
Lists are shown as columns plus rows. Logs are grouped by pod. A line that repeats within a pod (a crash loop prints the same lines on every restart) is shown once, with how many times it appeared and its first and last time. The alerting pod and every WARN/ERROR/FATAL line are kept; routine INFO lines of other pods are summarised as a count with the first and last time and one example.
An entry with "same_result_as" returned exactly what that earlier entry returned: read the earlier one.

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


# One Groq request may not exceed 8000 tokens on the free tier. Measured on a real
# request: this kind of JSON costs about one token per 2.2 characters (17,400
# characters were counted as 8,041 tokens and refused). 15,000 leaves a margin.
MAX_PROMPT_CHARS = 15_000
HIDDEN = "not shown: too large for one request, and not cited by the Investigator"


def compact(result):
    """Lists of same-shaped records (events, history) become one header plus rows,
    so keys are not repeated on every line. Nothing is dropped."""
    if isinstance(result, list) and result and all(isinstance(r, dict) for r in result):
        columns = list(dict.fromkeys(k for r in result for k in r))
        return {"columns": columns, "rows": [[r.get(c) for c in columns] for r in result]}
    return result


def collapse_repeats(lines: list[dict]) -> list[list]:
    """One row per distinct line, in order of first appearance: [first, last, count, level, message].
    A crash-looping pod prints the same start-up lines on every restart."""
    rows: dict[tuple, list] = {}
    for line in lines:
        key = (line.get("level"), line.get("message"))
        if key in rows:
            rows[key][1] = line.get("timestamp")
            rows[key][2] += 1
        else:
            rows[key] = [line.get("timestamp"), line.get("timestamp"), 1, *key]
    return list(rows.values())


def compact_logs(lines: list[dict], alert_pod: str) -> dict:
    """Logs grouped by pod, repeated lines collapsed. Routine INFO lines of other pods
    are summarised: they only show that those pods are healthy, and they cost most of the tokens."""
    by_pod: dict[str, list[dict]] = {}
    for line in lines:
        by_pod.setdefault(line.get("pod", "?"), []).append(line)
    pods = {}
    for pod, pod_lines in by_pod.items():
        keep = [l for l in pod_lines if pod == alert_pod or l.get("level") != "INFO"]
        info = [l for l in pod_lines if l not in keep]
        entry: dict = {"lines": collapse_repeats(keep)}
        if info:
            entry["info_lines_summarised"] = {
                "count": len(info), "first": info[0].get("timestamp"), "last": info[-1].get("timestamp"),
                "example": info[0].get("message"),
            }
        pods[pod] = entry
    return {"columns": ["first", "last", "count", "level", "message"], "pods": pods}


def size(value) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


def review_view(
    evidence: list[Evidence], alert: Alert, cited: set[str] = frozenset(), max_chars: int | None = None
) -> list[dict]:
    """The ledger as the Reviewer sees it. Groq's free tier allows 8000 tokens
    per minute, and one request may not exceed that, so the evidence is compacted:

    1. A tool result that an earlier entry already returned is not repeated
       (a follow-up question often makes a specialist call the same tool again).
    2. Lists and logs are compacted (see `compact` and `compact_logs`).
    3. Last resort, only if the view is still over `max_chars`: the largest results the
       Investigator did not cite are hidden, and the view says so. A smaller review
       is better than an investigation that fails at its last step."""
    view, first_with, same_as = [], {}, {}
    for e in evidence:
        entry = {"id": e.id, "tool": e.tool, "arguments": e.arguments}
        key = (e.tool, json.dumps(e.result, sort_keys=True, default=str))
        if key in first_with:
            same_as[e.id] = entry["same_result_as"] = first_with[key]
        else:
            first_with[key] = e.id
            if e.tool == "get_pod_logs" and isinstance(e.result, list):
                entry["result"] = compact_logs(e.result, alert.pod)
            else:
                entry["result"] = compact(e.result)
        view.append(entry)

    if max_chars is not None:
        keep = set(cited) | {same_as[i] for i in cited if i in same_as}
        hideable = sorted((v for v in view if "result" in v and v["id"] not in keep), key=size)
        while hideable and size(view) > max_chars:
            hideable.pop()["result"] = HIDDEN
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


def build_messages(
    alert: Alert, output: InvestigatorOutput, evidence: list[Evidence], log: Log = lambda _: None
) -> list[dict]:
    """The Reviewer's request, kept under MAX_PROMPT_CHARS."""
    system = INSTRUCTIONS.format(schema=schema_of(ReviewerVerdict))
    alert_part = "Alert:\n" + alert.model_dump_json(indent=1)
    answer_part = "Investigator's answer:\n" + output.model_dump_json(exclude={"evidence_requests"})
    room = MAX_PROMPT_CHARS - len(system) - len(alert_part) - len(answer_part)
    view = review_view(evidence, alert, set(cited_ids(output)), max_chars=room)
    hidden = [entry["id"] for entry in view if entry.get("result") == HIDDEN]
    if hidden:
        log(f"  [reviewer] ledger too large for one request: results hidden for {', '.join(hidden)}")
    ledger_part = "Evidence ledger:\n" + json.dumps(view, separators=(",", ":"), default=str)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join([alert_part, ledger_part, answer_part])},
    ]


async def run_reviewer(
    alert: Alert,
    output: InvestigatorOutput,
    evidence: list[Evidence],
    client: AsyncGroq,
    model: str = DEFAULT_MODEL,
    log: Log = lambda _: None,
) -> ReviewerVerdict:
    messages = build_messages(alert, output, evidence, log)
    return await ask_json(client, model, messages, ReviewerVerdict, label="reviewer", log=log)
