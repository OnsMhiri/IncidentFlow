"""Feed the Reviewer a deliberately wrong diagnosis for scenario 1. It must reject.

The evidence is real (collected through MCP, no LLM). The diagnosis blames
dep-4817 (notification-service), a false lead: it was deployed 11 minutes
AFTER payment-api started crashing.

    uv run python scripts/review_wrong_diagnosis.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import groq
from dotenv import load_dotenv

from agents.llm import DEFAULT_MODEL
from agents.reviewer import run_reviewer
from agents.schemas import Alert, Hypothesis, InvestigatorOutput
from agents.toolbox import IncidentToolbox
from mcp_server.tools import get_alert


async def main() -> int:
    alert = Alert.model_validate(get_alert("INC-001"))
    async with IncidentToolbox("INC-001") as toolbox:
        logs = await toolbox.call("log_analyst", "get_pod_logs", {"service": "payment-api"})
        status = await toolbox.call("infrastructure_analyst", "get_pod_status", {"namespace": "production", "pod_name": alert.pod})
        history = await toolbox.call("deployment_analyst", "get_deployment_history", {})
        notify = await toolbox.call("deployment_analyst", "get_deployment_diff", {"deployment_id": "dep-4817"})
        evidence = toolbox.ledger.items

    wrong = InvestigatorOutput(
        reasoning=(
            "notification-service was deployed (dep-4817) shortly before the alert fired. "
            "payment-api calls notification-service, so the new version broke it and payment-api now crashes."
        ),
        hypotheses=[Hypothesis(
            root_cause="dep-4817 (notification-service 1.8.3 -> 1.9.0) broke payment-api",
            supporting_evidence_ids=[history.id, notify.id, status.id],
            confidence="high",
        )],
        recommended_actions=["Roll back dep-4817"],
    )
    print(f"Evidence: {[e.id for e in evidence]} (logs {logs.id}, status {status.id}, history {history.id}, diff {notify.id})")
    print(f"Wrong diagnosis: {wrong.hypotheses[0].root_cause}\n")

    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    verdict = await run_reviewer(alert, wrong, evidence, groq.AsyncGroq(max_retries=0), model, log=print)
    print(f"Reviewer decision: {verdict.decision}")
    for o in verdict.objections:
        print(f"  - {o}")
    ok = verdict.decision == "rejected"
    print("\nPASS: the wrong diagnosis was rejected" if ok else "\nFAIL: the Reviewer approved a wrong diagnosis")
    return 0 if ok else 1


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    if not os.environ.get("GROQ_API_KEY"):
        sys.exit("GROQ_API_KEY is not set. Put it in .env")
    sys.exit(asyncio.run(main()))
