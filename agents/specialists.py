"""The three specialist agents: Log Analyst, Infrastructure Analyst and
Deployment Analyst.

Each one runs the same two steps:
1. Tool loop: the model calls its own MCP tools; every result is stored in
   the evidence ledger and sent back with its evidence id.
2. Report: the model writes its findings as JSON, which code validates
   against the schema and against the ledger (only ids this agent collected).

With a `request`, the specialist answers one targeted question from the
Investigator instead of running its general mission.
"""

from __future__ import annotations

import json
from typing import Any

from groq import AsyncGroq
from pydantic import BaseModel

from agents.llm import DEFAULT_MODEL, AgentFailed, Log, ask_json, chat, schema_of
from agents.schemas import Alert, EvidenceRequest, Finding, Specialist, SpecialistReport
from agents.toolbox import IncidentToolbox, ToolCallFailed, ToolNotAllowed

__all__ = ["DEFAULT_MODEL", "SpecialistFailed", "run_specialist"]

MAX_TOOL_TURNS = 6

COMMON_RULES = """Rules:
- Every fact must come from a tool result. Do not use outside knowledge about this system, and do not guess the root cause beyond what your data shows.
- Each tool result comes with an evidence_id. Cite only those ids, exactly as written (format EV-001).
- Report false leads too: something that looks suspicious but does not explain the alert is a finding with relevance "unrelated", and its statement says why.
- Give exact values: timestamps, pod names, versions, exit codes, field names, old and new values.
- If you cannot check something with your tools, list it in missing_information instead of guessing."""

MISSIONS: dict[Specialist, str] = {
    "log_analyst": """You are the Log Analyst in an incident investigation team. You only see pod logs.
Mission: find the log lines that matter and when they started.
- Read the logs from well before the alert until the alert, so you can compare before and after.
- Compare the alerting pod with the other pods of the same service.
- Note how each run of the alerting pod ends. If the logs stop with no error, or the pod has no logs at all, that is a finding.
- Warnings or errors that also appear on healthy pods, or before the problem started, are probably noise: say so.""",
    "infrastructure_analyst": """You are the Infrastructure Analyst in an incident investigation team. You only see pod status and Kubernetes events.
Mission: find resource, restart, image or probe problems of the alerting pod.
- Check the alerting pod's status, restart count, waiting reason, last termination reason and exit code, image, node and resources.
- Compare it with a healthy pod of the same service if one exists (pod names are in the events).
- Read the events in time order. Events about other services or other nodes may be unrelated: check whether they touch the alerting pod.
- Quote the exact error message of failing events.""",
    "deployment_analyst": """You are the Deployment Analyst in an incident investigation team. You only see deployment history and deployment diffs.
Mission: find what changed before the alert, and what is unrelated.
- Read the history of the whole namespace (leave service empty), so deployments of other services are visible.
- Get the diff of the alerting service's most recent deployment, and of any other deployment close in time to the alert.
- For each deployment, say which service it touched, when, and what exactly changed (field, old value, new value).
- A deployment of another service is unrelated unless its diff changes something the alerting service uses: say so explicitly.""",
}

REPORT_INSTRUCTIONS = """You have finished collecting evidence. Now write your report.
Answer with one JSON object only, matching this JSON schema:
{schema}
- relevance is "related" if the finding helps explain the alert, "unrelated" if it is a false lead, "unclear" otherwise.
- evidence_ids lists only ids you received from your tools: {ids}.
- Do not include the root cause as a finding unless your own data shows it."""

FOLLOW_UP = """The Investigator has read the first reports and asks you one targeted question.
Question: {question}
Why it matters: {reason}
Use your tools to answer it with exact values. Report only what this question needs; findings already reported do not need repeating."""


class SpecialistAnswer(BaseModel):
    """What the model writes. The agent name is added by code."""

    findings: list[Finding]
    missing_information: list[str] = []


class SpecialistFailed(AgentFailed):
    """The specialist could not produce a valid report."""


async def run_specialist(
    agent: Specialist,
    alert: Alert,
    toolbox: IncidentToolbox,
    client: AsyncGroq,
    model: str = DEFAULT_MODEL,
    log: Log = lambda _: None,
    request: EvidenceRequest | None = None,
) -> SpecialistReport:
    first_id = len(toolbox.ledger)
    task = "Alert received:\n" + alert.model_dump_json(indent=2)
    if request is not None:
        task += "\n\n" + FOLLOW_UP.format(question=request.question, reason=request.reason)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": MISSIONS[agent] + "\n\n" + COMMON_RULES},
        {"role": "user", "content": task},
    ]
    await _collect_evidence(agent, toolbox, client, model, messages, log)
    own_ids = sorted(e.id for e in toolbox.ledger.items[first_id:] if e.collected_by == agent)
    if not own_ids:
        raise SpecialistFailed(f"{agent} never called a tool")
    return await _write_report(agent, own_ids, toolbox, client, model, messages, log)


async def _collect_evidence(agent, toolbox, client, model, messages, log) -> None:
    tools = toolbox.tools_for(agent)
    for turn in range(1, MAX_TOOL_TURNS + 1):
        response = await chat(
            client, log, model=model, messages=messages, tools=tools, tool_choice="auto", temperature=0
        )
        message = response.choices[0].message
        calls = message.tool_calls or []
        if not calls:
            return
        messages.append({
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in calls
            ],
        })
        for call in calls:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": await _run_call(agent, toolbox, call, log)})
    log(f"  [{agent}] stopped after {MAX_TOOL_TURNS} tool turns")


async def _run_call(agent, toolbox, call, log) -> str:
    name = call.function.name
    try:
        arguments = json.loads(call.function.arguments or "{}")
        evidence = await toolbox.call(agent, name, arguments)
    except json.JSONDecodeError as exc:
        log(f"  [{agent}] {name}: unreadable arguments")
        return f"Error: arguments are not valid JSON ({exc})"
    except (ToolNotAllowed, ToolCallFailed) as exc:
        log(f"  [{agent}] {name}: refused or failed: {exc}")
        return f"Error: {exc}"
    size = f"{len(evidence.result)} items" if isinstance(evidence.result, list) else "1 object"
    log(f"  [{agent}] {evidence.id} {name}({arguments}) -> {size}")
    return json.dumps({"evidence_id": evidence.id, "result": evidence.result}, separators=(",", ":"))


async def _write_report(agent, own_ids, toolbox, client, model, messages, log) -> SpecialistReport:
    messages.append({
        "role": "user",
        "content": REPORT_INSTRUCTIONS.format(schema=schema_of(SpecialistAnswer), ids=", ".join(own_ids)),
    })

    def check(answer: SpecialistAnswer) -> list[str]:
        cited = {i for f in answer.findings for i in f.evidence_ids}
        unknown = sorted(cited - set(own_ids))
        problems = []
        if unknown:
            problems.append(f"these evidence ids are not yours or do not exist: {unknown}. Use only: {own_ids}")
        if not answer.findings:
            problems.append("the report has no findings")
        return problems

    try:
        answer = await ask_json(client, model, messages, SpecialistAnswer, check=check, label=agent, log=log)
    except AgentFailed as exc:
        raise SpecialistFailed(f"{agent} did not produce a valid report: {exc}") from exc
    return SpecialistReport(agent=agent, **answer.model_dump())
