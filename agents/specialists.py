"""The three specialist agents: Log Analyst, Infrastructure Analyst and
Deployment Analyst.

Each one runs the same two steps:
1. Tool loop: the model calls its own MCP tools; every result is stored in
   the evidence ledger and sent back with its evidence id.
2. Report: the model writes its findings as JSON, which code validates
   against the schema and against the ledger (only ids this agent collected).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from groq import AsyncGroq, RateLimitError
from pydantic import BaseModel, ValidationError

from agents.schemas import Alert, Finding, Specialist, SpecialistReport
from agents.toolbox import IncidentToolbox, ToolCallFailed, ToolNotAllowed

DEFAULT_MODEL = "openai/gpt-oss-120b"
MAX_TOOL_TURNS = 6
REPORT_ATTEMPTS = 3
RATE_LIMIT_WAITS = 8  # Groq's free tier limits tokens per minute; wait and retry this many times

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


class SpecialistAnswer(BaseModel):
    """What the model writes. The agent name is added by code."""

    findings: list[Finding]
    missing_information: list[str] = []


class SpecialistFailed(Exception):
    """The specialist could not produce a valid report."""


async def run_specialist(
    agent: Specialist,
    alert: Alert,
    toolbox: IncidentToolbox,
    client: AsyncGroq,
    model: str = DEFAULT_MODEL,
    log: Callable[[str], None] = lambda _: None,
) -> SpecialistReport:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": MISSIONS[agent] + "\n\n" + COMMON_RULES},
        {"role": "user", "content": "Alert received:\n" + alert.model_dump_json(indent=2)},
    ]
    await _collect_evidence(agent, toolbox, client, model, messages, log)
    if not toolbox.ledger.ids(agent):
        raise SpecialistFailed(f"{agent} never called a tool")
    return await _write_report(agent, toolbox, client, model, messages, log)


async def _chat(client: AsyncGroq, log: Callable[[str], None], **request):
    """One Groq request. On a rate limit, say so, wait as long as Groq asks, and retry."""
    for attempt in range(RATE_LIMIT_WAITS + 1):
        try:
            return await client.chat.completions.create(**request)
        except RateLimitError as exc:
            if attempt == RATE_LIMIT_WAITS:
                raise
            wait = _retry_after(exc)
            log(f"  ... Groq rate limit reached, waiting {wait:.0f}s (retry {attempt + 1}/{RATE_LIMIT_WAITS})")
            await asyncio.sleep(wait)


def _retry_after(exc: RateLimitError) -> float:
    try:
        return min(max(float(exc.response.headers.get("retry-after", "")), 1.0), 90.0)
    except (ValueError, AttributeError):
        return 30.0


async def _collect_evidence(agent, toolbox, client, model, messages, log) -> None:
    tools = toolbox.tools_for(agent)
    for turn in range(1, MAX_TOOL_TURNS + 1):
        response = await _chat(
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


async def _write_report(agent, toolbox, client, model, messages, log) -> SpecialistReport:
    own_ids = sorted(toolbox.ledger.ids(agent))
    messages.append({
        "role": "user",
        "content": REPORT_INSTRUCTIONS.format(schema=json.dumps(SpecialistAnswer.model_json_schema()), ids=", ".join(own_ids)),
    })
    for attempt in range(1, REPORT_ATTEMPTS + 1):
        response = await _chat(
            client, log, model=model, messages=messages, response_format={"type": "json_object"}, temperature=0
        )
        text = response.choices[0].message.content or ""
        try:
            answer = SpecialistAnswer.model_validate_json(text)
            cited = [i for f in answer.findings for i in f.evidence_ids]
            unknown = toolbox.ledger.unknown_ids(cited, collected_by=agent)
            if unknown:
                raise ValueError(f"these evidence ids are not yours or do not exist: {unknown}. Use only: {own_ids}")
            if not answer.findings:
                raise ValueError("the report has no findings")
            return SpecialistReport(agent=agent, **answer.model_dump())
        except (ValidationError, ValueError) as exc:
            log(f"  [{agent}] report attempt {attempt} rejected: {str(exc).splitlines()[0]}")
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": f"That report is not valid: {exc}\nAnswer again with corrected JSON only."})
    raise SpecialistFailed(f"{agent} did not produce a valid report after {REPORT_ATTEMPTS} attempts")
