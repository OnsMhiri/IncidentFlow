# 🚨 IncidentFlow

**A team of AI agents that investigates a Kubernetes incident, cites its evidence, and gets challenged by a reviewer before it reports a root cause.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C?logo=langchain&logoColor=white) ![MCP](https://img.shields.io/badge/MCP-FastMCP-7C3AED) ![FastAPI](https://img.shields.io/badge/FastAPI-0.163-009688?logo=fastapi&logoColor=white) ![Groq](https://img.shields.io/badge/Groq-gpt--oss--120b-F55036) ![n8n](https://img.shields.io/badge/n8n-planned-EA4B71?logo=n8n&logoColor=white) ![tests](https://img.shields.io/badge/tests-135%20passed-2EA44F?logo=pytest&logoColor=white)

An alert arrives: `payment-api` is in `CrashLoopBackOff`. Instead of an engineer reading logs, events and deployments by hand, five agents do the investigation and return a report. They are read-only: they propose, a human decides.

**Status:** the investigation works end to end through the API on three **simulated** incidents. The n8n workflow (human approval, then GitHub issue) is **not built yet**. This is a learning project, not a production tool.

## 1. How it works

```mermaid
flowchart TD
    A["Alert"] --> API["FastAPI<br/>POST /api/incidents/investigate"]
    API --> L["Log Analyst"] & F["Infrastructure Analyst"] & D["Deployment Analyst"]
    L & F & D --> I["Investigator"]
    I -- "asks for more evidence (max 3)" --> SP["One specialist"]
    SP --> I
    I -- "hypothesis" --> R["Reviewer"]
    R -- "rejected (max 3 rounds)" --> I
    R -- "approved or unresolved" --> REP["Incident report (JSON)"]
    REP -.-> H["n8n: human approval,<br/>GitHub issue (planned)"]
```

| Agent | Sees only | Job |
|---|---|---|
| **Log Analyst** | Pod logs | Find the errors that matter and when they started |
| **Infrastructure Analyst** | Pod status, Kubernetes events | Find restart, resource or probe problems |
| **Deployment Analyst** | Deployment history and diffs | Find what changed, and what is unrelated |
| **Investigator** | The specialists' findings | Propose the root cause, rule out false leads, ask for missing evidence |
| **Reviewer** | The raw evidence and the Investigator's answer | Reject a diagnosis the evidence does not support |

**Three rules keep the agents honest:**

- **Facts come from tools.** The specialists read data through five read-only MCP tools. Every tool result gets an evidence id (`EV-001`, …) written by code, never by the model.
- **Every claim cites evidence.** Plain Python checks that each cited id exists. An invented id is rejected without asking the model.
- **Both loops always end.** At most 3 evidence requests and 3 review rounds. After 3 rejections the report is `unresolved`.

## 2. Results

Each alert was sent to the running API with the real LLM, and the report was compared with the answer key.

| # | Alert | Real cause | Found | Review | Time |
|---|---|---|---|---|---|
| 1 | `CrashLoopBackOff` on `payment-api` | A release renamed the ConfigMap key `PSP_API_URL` | ✅ | Approved, round 1 | 238 s |
| 2 | `PodRestartingFrequently` on `order-service` | A release lowered the memory limit to 384Mi | ✅ | Approved, round 1 | 302 s |
| 3 | `KubeDeploymentRolloutStuck` on `cart-api` | A release set an image tag that does not exist | ✅ | Approved, round 1 | 281 s |

- **False leads were ruled out** in every run (4 or 5 each), for example another service deployed 3 minutes before the alert.
- **The Reviewer rejects a wrong diagnosis.** Given a diagnosis that blames the wrong deployment, it rejected it and gave the reason: that deployment happened after the first crash.
- **Not seen yet:** a real run where the Reviewer rejects and the Investigator revises. That path is covered by tests with stub agents only.
- **A run takes 4 to 5 minutes**, almost all of it waiting on the rate limit of Groq's free tier.

## 3. Quick start

You need `git`, [uv](https://docs.astral.sh/uv/) and a free [Groq](https://console.groq.com) API key.

```bash
git clone https://github.com/OnsMhiri/IncidentFlow.git
cd IncidentFlow
cp .env.example .env                               # then set GROQ_API_KEY in .env
uv sync
uv run pytest -q                                   # expected: 135 passed (no LLM needed)
```

Run one investigation from the terminal:

```bash
uv run python scripts/run_investigation.py         # scenario 1, prints every step
uv run python scripts/run_investigation.py INC-002
```

Or through the API:

```bash
uv run uvicorn backend.main:app --port 8000
```

```bash
curl -s -m 600 -X POST http://localhost:8000/api/incidents/investigate -H 'content-type: application/json' -d @data/incidents/incident_001/alert.json
```

## 4. The API

| Method | Path | Answer |
|---|---|---|
| `GET` | `/health` | `{"status": "ok", ...}` |
| `POST` | `/api/incidents/investigate` | The incident report |

The request is the alert:

```json
{
  "incident_id": "INC-001",
  "service": "payment-api",
  "namespace": "production",
  "pod": "payment-api-7d89f6c5b4-q8x2m",
  "alert": "CrashLoopBackOff",
  "severity": "critical",
  "fired_at": "2026-11-12T14:12:30Z"
}
```

The report contains `review_status` (`approved` or `unresolved`), `root_cause`, `confirmed_facts`, `hypotheses`, `ruled_out`, `recommended_actions` and the full `evidence`.

Errors are JSON with a `detail` sentence:

| Code | Meaning |
|---|---|
| `422` | The alert is not valid. `problems` names each bad field |
| `404` | No data for that `incident_id` (only `INC-001` to `INC-003` exist) |
| `503` | The LLM cannot be used: no key, key rejected, or rate limited |
| `502` | The investigation started but did not finish |

## 5. Repository layout

```
IncidentFlow/
├── data/incidents/      three simulated incidents (JSON files that imitate kubectl)
├── data/ground_truth/   the answer keys, never given to the agents
├── mcp_server/          the five read-only tools and the MCP server
├── agents/              specialists, Investigator, Reviewer, schemas, evidence ledger
├── graph/               the LangGraph graph; investigate(alert) is the entry point
├── backend/main.py      the FastAPI app
├── scripts/             run one part by hand
└── tests/               135 tests, no LLM and no network needed
```

## 6. Limits and next steps

| Limit | Next step |
|---|---|
| No n8n workflow yet: no human approval, no GitHub issue | Build it: webhook, call the API, email approval, GitHub issue |
| Simulated incidents, never tested on a real cluster | Read-only `kubectl` behind the same five tools |
| Three scenarios, each run once | More scenarios and several runs each |
| 4 to 5 minutes per run on the free tier | A paid tier or a local model |
| The API has no authentication | Add a token before running it anywhere but a laptop |

## Authors

Ahmed Chakcha and Ons Mhiri.
