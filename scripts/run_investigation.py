"""Run one full investigation: specialists, Investigator, Reviewer, report.

    uv run python scripts/run_investigation.py            # INC-001
    uv run python scripts/run_investigation.py INC-002

Prints what every graph step changed, then the final IncidentReport.
Saves runs/<incident>/investigation.json (git-ignored).
Needs GROQ_API_KEY in .env; GROQ_MODEL is optional.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import groq
from dotenv import load_dotenv

from agents.llm import DEFAULT_MODEL
from agents.schemas import Alert
from graph.investigate import investigate
from mcp_server.tools import get_alert


def show_step(steps: list[dict]):
    def on_step(node: str, update: dict) -> None:
        steps.append({"node": node, "update": {k: _dump(v) for k, v in update.items()}})
        print(f"   state after {node}:")
        for key, value in update.items():
            if key == "evidence":
                print(f"     evidence += {[e.id for e in value]}")
            elif key in ("reports", "follow_ups"):
                for item in value:
                    rep = getattr(item, "report", item)
                    for f in rep.findings:
                        print(f"     {key} += [{rep.agent}] [{f.relevance}] {f.statement[:110]} {f.evidence_ids}")
            elif key == "investigator":
                for h in value.hypotheses:
                    print(f"     hypothesis ({h.confidence}): {h.root_cause[:120]} {h.supporting_evidence_ids}")
                for r in value.evidence_requests:
                    print(f"     evidence request -> {r.specialist}: {r.question}")
                for f in value.ruled_out:
                    print(f"     ruled out: {f.statement[:110]} {f.evidence_ids}")
            elif key == "report":
                continue
            elif key != "verdict":
                print(f"     {key} = {value}")
        print()
    return on_step


def _dump(value):
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


async def main(incident_id: str) -> int:
    alert = Alert.model_validate(get_alert(incident_id))
    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    print(f"{incident_id}: {alert.alert} on {alert.pod} | model {model}\n")
    steps: list[dict] = []
    started = time.monotonic()
    report = await investigate(alert, model=model, log=print, on_step=show_step(steps))
    seconds = time.monotonic() - started

    print("=" * 70)
    print(f"review_status: {report.review_status} after {report.review_rounds} round(s) | {seconds:.0f}s")
    print(f"root cause: {report.root_cause}")
    for a in report.recommended_actions:
        print(f"action: {a}")
    for o in report.reviewer_objections:
        print(f"open objection: {o}")

    out = ROOT / "runs" / incident_id / "investigation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"model": model, "seconds": round(seconds), "steps": steps,
                               "report": report.model_dump(mode="json")}, indent=2))
    print(f"\nSaved to {out.relative_to(ROOT)}. Answer key: data/ground_truth/incident_{incident_id[-3:]}.json")
    return 0


def cli() -> int:
    load_dotenv(ROOT / ".env")
    if not os.environ.get("GROQ_API_KEY"):
        print("GROQ_API_KEY is not set. Put it in .env")
        return 1
    try:
        return asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "INC-001"))
    except groq.AuthenticationError:
        print("The Groq API key was rejected. Check GROQ_API_KEY in .env")
    except groq.RateLimitError:
        print("Rate limited by Groq even after retries. Wait a minute and try again")
    except groq.APIStatusError as exc:
        print(f"Groq API error {exc.status_code}: {exc.message}")
    except groq.APIConnectionError as exc:
        print(f"Cannot reach Groq: {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(cli())
