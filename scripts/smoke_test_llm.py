"""Day 1 LLM smoke test: a Groq-hosted model calls get_pod_logs as a tool and
returns a valid Finding that cites an evidence id our code assigned.

Run from the repository root:
    uv run python scripts/smoke_test_llm.py            # scenario 1
    uv run python scripts/smoke_test_llm.py INC-002    # any scenario

Needs GROQ_API_KEY in .env. GROQ_MODEL is optional (see DEFAULT_MODEL).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import groq
from dotenv import load_dotenv
from pydantic import ValidationError

from agents.schemas import Evidence, Finding
from mcp_server.tools import get_alert, get_pod_logs

DEFAULT_MODEL = "openai/gpt-oss-120b"
MAX_TOOL_TURNS = 5

GET_POD_LOGS_TOOL = {
    "type": "function",
    "function": {
        "name": "get_pod_logs",
        "description": (
            "Read the log lines of a service's pods in a time window. "
            "Timestamps are ISO 8601 in UTC, for example 2026-11-12T13:50:00Z. "
            "Each result comes with an evidence_id that you must cite."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "description": "Service name, for example payment-api"},
                "start": {"type": "string", "description": "Start of the window (inclusive), ISO 8601 UTC"},
                "end": {"type": "string", "description": "End of the window (inclusive), ISO 8601 UTC"},
            },
            "required": ["service", "start", "end"],
            "additionalProperties": False,
        },
    },
}

SYSTEM = """You are the Log Analyst in an incident investigation team.
You only see pod logs, through the get_pod_logs tool.

First call get_pod_logs to read the logs around the alert (for example from 30 minutes before the alert until the alert).
Rules:
- Every fact must come from a tool result. Do not use outside knowledge about this system.
- Cite only evidence ids returned by the tool, exactly as written (format EV-001).
- If the logs do not show the cause, say what they do show (for example, that the pod produced no logs)."""

FINAL_INSTRUCTIONS = f"""Now report the single most important finding about why the alerting pod is unhealthy.
Answer with one JSON object only, matching this JSON schema:
{json.dumps(Finding.model_json_schema())}
- relevance is "related" if the finding explains the alert, "unrelated" if it is noise, "unclear" otherwise.
- evidence_ids lists only ids returned by get_pod_logs."""


class EvidenceLedger:
    """Minimal ledger for the smoke test. Day 2 replaces it with the shared one.
    Ids come from this code, never from the model."""

    def __init__(self) -> None:
        self.items: list[Evidence] = []

    def record(self, tool: str, arguments: dict, result) -> str:
        evidence = Evidence(
            id=f"EV-{len(self.items) + 1:03d}",
            tool=tool,
            arguments=arguments,
            collected_by="log_analyst",
            result=result,
        )
        self.items.append(evidence)
        return evidence.id

    def ids(self) -> set[str]:
        return {e.id for e in self.items}


def run_tool(call, incident_id: str, ledger: EvidenceLedger) -> dict:
    """Execute one tool call and return the matching tool message."""

    def reply(content: str) -> dict:
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    if call.function.name != "get_pod_logs":
        return reply(f"Error: unknown tool {call.function.name}. Only get_pod_logs is available.")
    try:
        args = json.loads(call.function.arguments or "{}")
        lines = get_pod_logs(args["service"], args["start"], args["end"], incident_id=incident_id)
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        return reply(f"Error: {exc!r}. Call get_pod_logs with service, start and end.")
    evidence_id = ledger.record("get_pod_logs", args, lines)
    print(f"  tool call get_pod_logs({args}) -> {len(lines)} lines, stored as {evidence_id}")
    return reply(json.dumps({"evidence_id": evidence_id, "lines": lines}))


def collect_evidence(client: groq.Groq, model: str, messages: list, incident_id: str, ledger: EvidenceLedger) -> None:
    """Step 1: let the model call get_pod_logs until it stops asking for tools."""
    for turn in range(1, MAX_TOOL_TURNS + 1):
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=[GET_POD_LOGS_TOOL],
            tool_choice="auto",
            temperature=0,
        )
        message = response.choices[0].message
        calls = message.tool_calls or []
        print(f"turn {turn}: {len(calls)} tool call(s)")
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
        messages.extend(run_tool(c, incident_id, ledger) for c in calls)
    print(f"  stopped after {MAX_TOOL_TURNS} tool turns")


def write_finding(client: groq.Groq, model: str, messages: list) -> Finding:
    """Step 2: ask for the Finding as JSON and validate it. One retry with the error."""
    messages.append({"role": "user", "content": FINAL_INSTRUCTIONS})
    for attempt in (1, 2):
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            response_format={"type": "json_object"},
            temperature=0,
        )
        text = response.choices[0].message.content or ""
        try:
            return Finding.model_validate_json(text)
        except ValidationError as exc:
            print(f"  attempt {attempt}: invalid Finding ({exc.error_count()} errors)")
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": f"That JSON is not a valid Finding:\n{exc}\nAnswer again with corrected JSON only."})
    raise RuntimeError("The model did not produce a valid Finding after 2 attempts")


def investigate(incident_id: str, model: str) -> tuple[Finding, EvidenceLedger]:
    client = groq.Groq()
    ledger = EvidenceLedger()
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "Alert received:\n" + json.dumps(get_alert(incident_id), indent=2)},
    ]

    collect_evidence(client, model, messages, incident_id, ledger)
    if not ledger.items:
        raise RuntimeError("The model never called get_pod_logs")

    finding = write_finding(client, model, messages)
    unknown = set(finding.evidence_ids) - ledger.ids()
    if unknown:
        raise RuntimeError(f"Finding cites evidence ids that do not exist: {sorted(unknown)}")
    return finding, ledger


def main() -> int:
    load_dotenv()
    incident_id = sys.argv[1] if len(sys.argv) > 1 else "INC-001"
    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    if not os.environ.get("GROQ_API_KEY"):
        print("FAIL: GROQ_API_KEY is not set. Put it in .env (see .env.example)")
        return 1

    print(f"Smoke test on {incident_id} with {model}")
    try:
        finding, ledger = investigate(incident_id, model)
    except groq.AuthenticationError:
        print("FAIL: the API key was rejected. Check GROQ_API_KEY in .env")
        return 1
    except groq.NotFoundError:
        print(f"FAIL: model '{model}' not found. Set GROQ_MODEL in .env to a model from the Groq console")
        return 1
    except groq.RateLimitError:
        print("FAIL: rate limited by Groq. Wait a minute and run again")
        return 1
    except groq.APIConnectionError as exc:
        print(f"FAIL: cannot reach the Groq API: {exc}")
        return 1
    except groq.APIStatusError as exc:
        print(f"FAIL: Groq API error {exc.status_code}: {exc.message}")
        return 1
    except RuntimeError as exc:
        print(f"FAIL: {exc}")
        return 1

    print("\nPASS: valid Finding")
    print(finding.model_dump_json(indent=2))
    print(f"Evidence in ledger: {sorted(ledger.ids())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
