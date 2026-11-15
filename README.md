# IncidentFlow

**A multi-agent AI system that investigates Kubernetes incidents using LangGraph, MCP and n8n.**

> **Status:** learning project and prototype, built by two people in 5 days. It runs on **simulated** Kubernetes incidents, not on a real cluster. See [What it is not](#what-it-is-not).

---

## The idea

An alert arrives: the `payment-api` pods are in `CrashLoopBackOff`.

Normally, an engineer opens the logs, checks the pod status, reads the Kubernetes events, looks at the latest deployments, compares configurations, and tries to connect the dots by hand. A classic mistake is to blame the most recent deployment only because its timing looks suspicious.

IncidentFlow automates this investigation with a **team of AI agents**, the way a real incident team works:

- specialists each look at **their own data**,
- a lead **combines their findings** and asks for more evidence when something is missing or contradictory,
- a reviewer **challenges the conclusion** before anything is reported,
- a **human approves** before any ticket is created.

The agents never modify the cluster. They propose, a human decides.

---

## What it does

| What it does | Example |
|---|---|
| Receives an alert automatically | An n8n webhook receives `CrashLoopBackOff` on `payment-api` |
| Collects evidence with tools | Logs, pod status, events and deployments come from MCP tools, never from the model's memory |
| Uses specialist agents | Three specialists investigate in parallel, each with its own tools |
| Asks for more evidence | The Investigator asks for the exact deployment diff to confirm a suspicion |
| Revises its hypothesis | Evidence contradicts the first idea, so the conclusion changes |
| Gets challenged | An independent Reviewer rejects diagnoses that are not supported |
| Separates facts from guesses | Confirmed evidence and hypotheses are labeled differently in the report |
| Asks for human approval | n8n sends the diagnosis with Approve / Reject |
| Creates a ticket | After approval, n8n opens a GitHub issue |

---

## How it works

```
 n8n workflow
   Webhook (alert) --> validate --> HTTP request
                                         |
                                         v
                              FastAPI  POST /api/incidents/investigate
                                         |
                                         v
   LangGraph multi-agent graph (shared investigation state)

     +---------------+  +----------------------+  +--------------------+
     | Log Analyst   |  | Infrastructure       |  | Deployment         |
     |               |  | Analyst              |  | Analyst            |   parallel
     +-------+-------+  +----------+-----------+  +---------+----------+
             |      findings + evidence ids      |          |
             +------------------+----------------+----------+
                                v
                       +-----------------+   requests extra evidence
                       |  Investigator   | <---------------------------+
                       +--------+--------+                             |
                                | hypothesis                           |
                                v                                      |
                       +-----------------+   challenge: not supported  |
                       |    Reviewer     | ----------------------------+
                       +--------+--------+   (max 3 rounds)
                                | approved, or unresolved
                                v
                         Incident report (JSON)
                                |
                                v
 n8n workflow: message with Approve / Reject
   --> on approval: create GitHub issue, update incident status

 Agents reach their tools through one MCP server (read-only).
```

Step by step:

1. **Alert.** n8n receives the alert, validates it, and calls the API.
2. **First look.** The three specialists work in parallel and report structured findings with evidence ids.
3. **Hypotheses.** The Investigator reads the findings and proposes one or more root causes.
4. **Evidence loop.** If evidence is missing or contradictory, the Investigator requests a targeted check from a specialist.
5. **Review.** The Reviewer approves, or sends the diagnosis back with a specific objection (max 3 rounds). If it is still rejected, the incident ends as `unresolved`.
6. **Approval and ticket.** n8n asks a human to approve. After approval it creates the GitHub issue.

**Design choices**

- **Orchestrated graph, not free chat.** A graph with conditional edges is easier to control and test than agents talking freely.
- **Partial information.** Each agent only receives the MCP tools it needs. This is enforced in the LangGraph client, which decides which tools each agent gets. The MCP server itself exposes all tools.
- **Read-only agents.** No agent can change the cluster.
- **Facts come from tools.** Every tool result gets an evidence id. Agents must cite evidence ids, and a plain-Python check verifies that cited ids exist.

---

## Why this project

We built it to learn three technologies by giving each a real job:

| Technology | What we learn | Its role in IncidentFlow |
|---|---|---|
| **LangGraph (multi-agent)** | Roles, shared state, conditional routing, revision loops | Orchestrates the agents, the evidence requests and the review loop |
| **MCP** | Building a server and exposing tools | One MCP server with five read-only Kubernetes tools |
| **n8n** | Webhooks, workflows, human approval, integrations | One workflow: alert in, human approval, GitHub issue out |

Other reasons:

- **It solves a real problem.** Every DevOps team investigates incidents by hand.
- **It shows real multi-agent behavior.** Partial information, evidence requests, hypothesis revision and independent review.
- **It matches our profile.** Kubernetes, DevOps and AI engineering.
- **It is safe.** Agents propose, humans approve.

---

## The agents

| Agent | Sees only | Mission |
|---|---|---|
| **Log Analyst** | Pod logs | Find the errors that matter and when they started |
| **Infrastructure Analyst** | Pod status and Kubernetes events | Find resource, restart or probe problems |
| **Deployment Analyst** | Deployment history and diffs | Find what changed, and what is unrelated |
| **Investigator** | The specialists' structured findings | Propose root-cause hypotheses and request missing evidence |
| **Reviewer** | The evidence ledger and the Investigator's reasoning | Reject diagnoses that are not supported by evidence |

All agents can run on the same LLM with different system prompts, tools and output formats. Each agent returns structured output (validated with Pydantic): findings, evidence sources, hypotheses and missing information.

---

## MCP tools

One MCP server, five read-only tools:

| Tool | Used by | Returns |
|---|---|---|
| `get_pod_logs(service, start, end)` | Log Analyst | Log lines for a pod in a time window |
| `get_pod_status(namespace, pod_name)` | Infrastructure Analyst | Status, restart count, last termination reason, limits |
| `get_kubernetes_events(namespace)` | Infrastructure Analyst | Kubernetes events for the namespace |
| `get_deployment_history(service)` | Deployment Analyst | Recent deployments with versions and timestamps |
| `get_deployment_diff(deployment_id)` | Deployment Analyst | What a given deployment actually changed |

The tools read JSON files that imitate `kubectl` output. Because the tool names and signatures stay the same, the data source could later be swapped for real read-only `kubectl` commands without changing the agents.

---

## n8n workflow

n8n handles everything around the investigation, in one workflow that pauses while it waits for the human decision:

1. **Webhook** receives the alert:
   ```json
   {
     "incident_id": "INC-001",
     "service": "payment-api",
     "namespace": "production",
     "pod": "payment-api-7d89",
     "alert": "CrashLoopBackOff",
     "severity": "critical"
   }
   ```
2. **Validation** of the required fields.
3. **HTTP request** to the FastAPI endpoint, which runs the LangGraph investigation.
4. **Approval step:** the responsible engineer receives the root cause, evidence and recommended actions, and can approve or reject. The workflow waits for the answer.
5. **IF approved:** a **GitHub issue** is created with severity, service, root cause, evidence and recommended action, and the incident status is updated with the issue URL.
6. **Otherwise:** the incident status is set to rejected.

Issue creation lives in n8n and not in MCP on purpose: if an agent could create the issue directly, the human approval step would be meaningless.

> Check on Day 1 that the channel you choose (email, Telegram, Slack...) supports a "send and wait for response" step. If it does not, fall back to two workflows: one that sends the approval message with Approve / Reject links, and one that receives the decision through a webhook and creates the issue.

---

## Data and scenarios

Five simulated incidents, each with a known root cause and at least one **distractor** (for example an unrelated service deployed shortly before the incident):

| Scenario | Symptom | Expected root cause |
|---|---|---|
| 1. Missing ConfigMap | Application error at startup | Configuration variable missing |
| 2. Memory limit | Repeated restarts | Memory limit lowered in a deployment |
| 3. Wrong image tag | Image cannot be pulled | Non-existent image tag |
| 4. Probe failure | Pod never becomes ready | Wrong probe port or path |
| 5. Missing Secret | Application cannot start | Kubernetes Secret not found |

In some scenarios the pod status is deliberately vague, and the useful clue sits in the events or in the deployment diff, so the agents have to reason instead of reading the answer.

Each scenario has a separate **ground truth** file (expected root cause, expected evidence, distractors). It is used only to check the results and is never exposed to the agents.

---

## What does what (team split)

Two people, **Person A** and **Person B**. We **both build agents**, and we build the LangGraph graph together, because that is the core of what we want to learn.

| Component | Person A | Person B |
|---|---|---|
| Scenarios and ground truth | Writes scenarios 1 to 3 | Writes scenarios 4 and 5 |
| MCP server and tools | Builds the server and the log and status tools | Builds the events and deployment tools |
| Specialist agents | **Log Analyst**, **Infrastructure Analyst** | **Deployment Analyst** |
| Central agents | **Investigator** (evidence requests, hypotheses) | **Reviewer** (challenge, approve or reject) |
| LangGraph graph | Together | Together |
| FastAPI endpoint | Builds it | |
| n8n workflow | Tests it with fake calls (Day 4, in pair) | Builds it (Day 4, in pair) |
| README, diagram, demo | Together | Together |

Agree on these two things first (Day 0), so we can work in parallel:

1. The **JSON format of an incident** (logs, status, events, deployments, diffs).
2. The **structured output of an agent** (findings, evidence ids, hypotheses, missing information) and the **final report format**.

### 5-day plan

| Day | Goal | Done when |
|---|---|---|
| 1 | Scenarios and tool functions. Smoke tests: one tool call with our LLM, and each of us builds an n8n hello-world webhook (also check the approval step) | We can query an incident from Python, and we know our LLM and n8n work |
| 2 | MCP server with the 5 tools, and the three specialist agents calling them | Each specialist answers using only its own tools, through MCP |
| 3 | Investigator, Reviewer and the LangGraph loop | The Reviewer can reject and the Investigator revises |
| 4 | FastAPI endpoint, then the n8n workflow built in pair | Webhook, report, approval and GitHub issue work end to end |
| 5 | Test all 5 scenarios, README, architecture diagram, demo recording | Recorded demo |

**If we fall behind, cut the automatic GitHub issue first. Never cut:** scenarios with a known cause, the independent Reviewer, read-only tools, the human approval step.

---

## Project structure

```
incidentflow/
├── data/
│   ├── incidents/
│   │   ├── incident_001/
│   │   │   ├── pod_logs.json
│   │   │   ├── pod_status.json
│   │   │   ├── events.json
│   │   │   ├── deployments.json
│   │   │   └── deployment_diffs.json
│   │   └── ...                    # incident_002 to incident_005
│   └── ground_truth/              # reference answers, never read by agents
├── mcp_server/
│   └── server.py                  # FastMCP server with the 5 tools
├── agents/                        # prompts, output schemas, agent nodes
├── graph/                         # LangGraph state, nodes and edges
├── backend/
│   └── main.py                    # FastAPI app
├── workflows/                     # exported n8n workflow (JSON)
├── tests/
└── README.md
```

This is the target layout. We will adjust it as the code evolves.

---

## What it is not

- **Not a production tool.** It runs on simulated incidents and has not been tested on real infrastructure.
- **Not a replacement for engineers.** It proposes a diagnosis, and a human decides and approves.
- **Not a monitoring system.** There is no Prometheus, Loki or automatic alert detection. Alerts are sent to the webhook manually.
- **Not a chatbot that explains Kubernetes errors.** It investigates with tools, cites its evidence, and gets challenged.

---

## Future work

- Replace the JSON files with real read-only `kubectl` commands against a test cluster (kind or minikube).
- More scenario variants, with different distractors and deployment orders.
- A knowledge base of past incidents so the Investigator can find similar cases.
- Persistence with a database and a dashboard (for example Streamlit).
- Additional data sources through MCP, such as metrics and CI/CD pipelines.

---

## Authors

Person A and Person B (replace with your names).
