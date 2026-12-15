# 🚨 IncidentFlow

**A team of AI agents that investigates a Kubernetes incident, cites its evidence, and gets challenged by a reviewer before it reports a root cause.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C?logo=langchain&logoColor=white) ![MCP](https://img.shields.io/badge/MCP-FastMCP-7C3AED) ![FastAPI](https://img.shields.io/badge/FastAPI-0.163-009688?logo=fastapi&logoColor=white) ![Groq](https://img.shields.io/badge/Groq-gpt--oss--120b-F55036) ![n8n](https://img.shields.io/badge/n8n-2.x-EA4B71?logo=n8n&logoColor=white) ![tests](https://img.shields.io/badge/tests-150%20passed-2EA44F?logo=pytest&logoColor=white)

An alert arrives: `payment-api` is in `CrashLoopBackOff`. Instead of an engineer reading logs, events and deployments by hand, five agents do the investigation and return a report. They are read-only: they propose, a human decides.

**Status:** the investigation works end to end through the API on three **simulated** incidents. An n8n workflow wraps it: it takes the alert, emails the report to a human, and opens a GitHub issue only after that person approves. This is a learning project, not a production tool.

## 1. How it works

![IncidentFlow architecture: three specialist agents run in parallel with their own read-only MCP tools and write to an evidence ledger; the Investigator finds the root cause and asks for follow-ups; a code check rejects invented evidence; the Reviewer re-reads the raw evidence; n8n asks a human before opening a GitHub issue](docs/architecture.svg)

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
uv run pytest -q                                   # expected: 150 passed (no LLM needed)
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

## 4. The n8n workflow

`docker compose up -d` starts n8n with the workflow already imported and published, plus [Mailpit](https://mailpit.axllent.org), a local inbox that catches its emails. No mail account is needed.

| Step | Node | What happens |
|---|---|---|
| 1 | **Alert webhook** | `POST http://localhost:5678/webhook/incident` with the alert. Also accepts a Prometheus Alertmanager webhook (`incident_id`, `service`, `namespace`, `pod`, `severity` as labels) |
| 2 | **Check alert** | Answers right away: `202` started, `422` bad alert (names the fields), `401` wrong token |
| 3 | **Run investigation** | Calls the API, waiting up to 15 minutes |
| 4 | **Email report for approval** | Root cause, facts with evidence ids, false leads, actions, and two buttons: **Approve** and **Reject** |
| 5 | **Wait for decision** | Pauses until a button is clicked, for at most 24 hours. The links are signed by n8n |
| 6 | **Create GitHub issue** | On Approve only: an issue with the report in Markdown, labelled `incident`, `severity:…`, `reviewer:…`. The issue link is shown and emailed |

If the API fails, or GitHub refuses the issue, an email says why. On Reject or after 24 hours, nothing is opened.

![The IncidentFlow workflow in the n8n editor](docs/images/n8n-workflow.png)

<table>
<tr>
<td width="62%"><img src="docs/images/approval-email.png" alt="The approval email: ruled-out leads, recommended actions, and the Approve and Reject buttons"></td>
<td width="38%"><img src="docs/images/approved.png" alt="The page shown after clicking Approve, with the link to the new issue"></td>
</tr>
<tr>
<td><b>The approval email</b> for INC-001: ruled-out leads, actions, then the two buttons.</td>
<td><b>After Approve:</b> the issue link, also sent by email.</td>
</tr>
</table>

![An approved run in n8n: every node on the path to the GitHub issue is green](docs/images/n8n-execution.png)

<sub>Screenshots from a local run that replayed the saved reports of the real investigations in section 2, with a stand-in for the GitHub API, so the issue numbers are not real.</sub>

**Run it:**

```bash
docker compose up -d                                          # n8n on :5678, inbox on :8025
uv run uvicorn backend.main:app --host 0.0.0.0 --port 8000    # in another terminal
```

```bash
curl -s -X POST http://localhost:5678/webhook/incident -H 'content-type: application/json' -d @data/incidents/incident_001/alert.json
```

Open [localhost:8025](http://localhost:8025) about 5 minutes later and click a button. To open real issues, set `GITHUB_REPO` and `GITHUB_TOKEN` in `.env` (see [.env.example](.env.example)), then run `docker compose up -d` again.

The workflow is [workflows/incident_flow.json](workflows/incident_flow.json). It is imported again at every start, so that file is the source of truth: if you change the workflow in the editor (on first visit, n8n asks you to create a local owner account), export it over that file.

## 5. The API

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

## 6. Repository layout

```
IncidentFlow/
├── data/incidents/      three simulated incidents (JSON files that imitate kubectl)
├── data/ground_truth/   the answer keys, never given to the agents
├── mcp_server/          the five read-only tools and the MCP server
├── agents/              specialists, Investigator, Reviewer, schemas, evidence ledger
├── graph/               the LangGraph graph; investigate(alert) is the entry point
├── backend/main.py      the FastAPI app
├── docs/              the architecture diagram and the screenshots
├── workflows/           the n8n workflow, its local SMTP credential and the import script
├── scripts/             run one part by hand
└── tests/               150 tests, no LLM and no network needed
```

## 7. Limits and next steps

| Limit | Next step |
|---|---|
| Approval emails go to the local Mailpit inbox | Point the SMTP credential in n8n at a real mail server, or swap the email for Slack |
| One investigation at a time: the API answers only when the run is done | A job queue and a status endpoint |
| Simulated incidents, never tested on a real cluster | Read-only `kubectl` behind the same five tools |
| Three scenarios, each run once | More scenarios and several runs each |
| 4 to 5 minutes per run on the free tier | A paid tier or a local model |
| The API has no authentication | Add a token before running it anywhere but a laptop |

## Authors

Ahmed Chakcha and Ons Mhiri.
