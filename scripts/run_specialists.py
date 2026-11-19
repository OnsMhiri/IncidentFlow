"""Run the specialists on one incident and print their reports.

    uv run python scripts/run_specialists.py                         # INC-001, all three
    uv run python scripts/run_specialists.py INC-002
    uv run python scripts/run_specialists.py INC-001 log_analyst     # just one

Reports are also saved to runs/<incident>/specialists.json (git-ignored).
Needs GROQ_API_KEY in .env; GROQ_MODEL is optional.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import groq
from dotenv import load_dotenv

from agents.schemas import Alert
from agents.specialists import DEFAULT_MODEL, SpecialistFailed, run_specialist
from agents.toolbox import ALLOWED_TOOLS, IncidentToolbox
from mcp_server.tools import get_alert


async def main(incident_id: str, agents: list[str]) -> int:
    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    alert = Alert.model_validate(get_alert(incident_id))
    client = groq.AsyncGroq(max_retries=0)  # retries are done (and printed) in agents/specialists.py
    reports, failed = [], []

    print(f"{incident_id}: {alert.alert} on {alert.pod} | model {model}\n")
    async with IncidentToolbox(incident_id) as toolbox:
        for agent in agents:  # one at a time, to stay under Groq rate limits
            print(f"== {agent}")
            try:
                report = await run_specialist(agent, alert, toolbox, client, model, log=print)
            except SpecialistFailed as exc:
                print(f"  FAIL: {exc}\n")
                failed.append(agent)
                continue
            reports.append(report)
            for f in report.findings:
                print(f"  [{f.relevance:<9}] {f.statement}  {f.evidence_ids}")
            for m in report.missing_information:
                print(f"  [missing  ] {m}")
            print()

        out = ROOT / "runs" / incident_id / "specialists.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "incident_id": incident_id,
            "model": model,
            "reports": [r.model_dump() for r in reports],
            "evidence": [e.model_dump() for e in toolbox.ledger.items],
        }, indent=2, default=str))

    print(f"Evidence collected: {len(toolbox.ledger)} | saved to {out.relative_to(ROOT)}")
    print(f"Compare with the answer key: data/ground_truth/incident_{incident_id[-3:]}.json")
    return 1 if failed else 0


def cli() -> int:
    load_dotenv(ROOT / ".env")
    if not os.environ.get("GROQ_API_KEY"):
        print("GROQ_API_KEY is not set. Put it in .env")
        return 1
    incident_id = sys.argv[1] if len(sys.argv) > 1 else "INC-001"
    agents = sys.argv[2:] or list(ALLOWED_TOOLS)
    unknown = [a for a in agents if a not in ALLOWED_TOOLS]
    if unknown:
        print(f"Unknown agent(s) {unknown}. Choose from {list(ALLOWED_TOOLS)}")
        return 1
    try:
        return asyncio.run(main(incident_id, agents))
    except groq.AuthenticationError:
        print("The Groq API key was rejected. Check GROQ_API_KEY in .env")
    except groq.RateLimitError:
        print("Rate limited by Groq even after retries. Wait a minute, or run one agent at a time")
    except groq.APIStatusError as exc:
        print(f"Groq API error {exc.status_code}: {exc.message}")
    except groq.APIConnectionError as exc:
        print(f"Cannot reach Groq: {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(cli())
