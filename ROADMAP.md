# IncidentFlow roadmap

Five days, two people, **one person per day**. The last day is worked together.

| Day | Who | What |
|---|---|---|
| 1 | Person A | Tool functions and scenarios |
| 2 | Person B | MCP server and the three specialists |
| 3 | Person A | Investigator, Reviewer and the graph |
| 4 | Person B | API and n8n, end to end |
| 5 | Both | Testing, README and demo |

**How to use this file**

- Tick a box when the task is finished and pushed.
- Each day ends with a **Day check** and a **Handover**. The next person starts from the handover, so do not skip it.
- If a day's check does not pass, the next person finishes it first before starting their own list.

**Scope note.** One person per day gives four solo days instead of eight, so the plan below targets **three scenarios** (1, 2 and 3). Scenarios 4 and 5 are marked optional. Everything else in the README stays.

---

## Before Day 1: setup

### Already done

- [x] Project folders created
- [x] Scenario 1 written (`data/incidents/incident_001/`): renamed ConfigMap key, with five false leads
- [x] Answer key for scenario 1 (`data/ground_truth/incident_001.json`)
- [x] Shared formats in code (`agents/schemas.py`): alert, evidence, finding, hypothesis, agent outputs, final report
- [x] Data checks that run on every scenario (`tests/test_incident_data.py`)
- [x] Python dependencies managed with uv (`pyproject.toml`, `uv.lock`)
- [x] n8n Docker setup written (`docker-compose.yml`)

### Both (a short call before Day 1)

- [ ] Both read scenario 1 and `agents/schemas.py`, and agree on them (change them now, not on Day 3)
- [x] Choose the LLM and add its package (chosen: Groq, `uv add groq`; model set by `GROQ_MODEL` in `.env`)
- [ ] Commit and push the starting point
- [x] Agree where handover notes go (suggested: a `HANDOVER.md` file, newest day at the top)

### Person A (before Day 1)

- [x] `uv sync`, then `uv run pytest` passes (64 tests at the end of Day 1)
- [x] Create `.env` from `.env.example` with `GROQ_API_KEY` (never commit it)

### Person B (before Day 2)

- [ ] Clone the repository, `uv sync`, then `uv run pytest` passes
- [ ] Create `.env` from `.env.example` with `GROQ_API_KEY` (never commit it)
- [ ] `docker compose up -d`, then open `http://localhost:5678` and create the n8n account
- [ ] Create a GitHub repository for the issues n8n will open on Day 4

---

## Day 1: tool functions and scenarios (Person A)

**Goal:** every incident can be read from Python, and the LLM is proven to call a tool.

### Tool functions

- [x] Create `mcp_server/tools.py` (plain Python, no MCP yet), with an `incident_id` argument that maps to the incident folder
- [x] `get_pod_logs(service, start, end)`: returns only the lines inside the time window
- [x] `get_pod_status(namespace, pod_name)`: returns one pod, or a clear error if the pod does not exist
- [x] `get_kubernetes_events(namespace)`
- [x] `get_deployment_history(service)`: returns the whole namespace when no service is given, so unrelated deployments are visible
- [x] `get_deployment_diff(deployment_id)`: returns a clear error for an unknown id
- [x] Unit tests for the five functions against scenario 1

### Scenarios

- [x] Write scenario 2 (memory limit lowered in a deployment) with at least one false lead
- [x] Write the answer key for scenario 2
- [x] Write scenario 3 (image tag that does not exist) with at least one false lead
- [x] Write the answer key for scenario 3
- [x] `uv run pytest` passes for scenarios 1 to 3

### LLM smoke test

- [x] One script where the model calls `get_pod_logs` and returns a valid `Finding`
- [x] Note in the handover which settings were needed to get structured output working

### Tips for writing scenarios

- Copy `incident_001` and change it. Keep the same file names and field names.
- Make the pod status vague in at least one scenario, so the clue is in the events or the diff.
- Give each scenario a different kind of false lead, not always "another service was deployed".
- Check the timeline by hand: the cause must come before the first symptom.

### Day check

- [x] All five tool functions work on scenarios 1 to 3
- [x] `uv run pytest` passes
- [x] The LLM called a tool and returned a valid `Finding`

### Handover to Person B

- [x] Everything pushed
- [x] Handover note written: function names and arguments, how to run the smoke test, anything unfinished

---

## Day 2: MCP server and the three specialists (Person B)

**Goal:** each specialist answers using only its own tools, through MCP.

### Start of day

- [ ] Read the Day 1 handover, pull, run `uv run pytest` and the smoke test
- [x] n8n check (30 minutes, to avoid a surprise on Day 4): a webhook workflow that answers "hello"
- [x] Approval check: confirm the chosen channel (email, Telegram or Slack) can send a message and wait for a reply. If it cannot, Day 4 uses two workflows
  - Result: **email**. n8n 2.47.7's Send Email (SMTP) and Gmail nodes both have *Send and Wait for Response* with Approve / Disapprove buttons, so Day 4 uses **one workflow**.

### MCP server

- [x] Create the MCP server in `mcp_server/server.py` with FastMCP
- [x] Register the five functions as MCP tools
- [x] Script that lists the tools and calls each one through MCP

### Evidence and tool access

- [x] Evidence ledger: wraps every tool call, stores an `Evidence` with a new id (`EV-001`, `EV-002`, and so on), returns the id with the result. Ids come from code, never from the model
- [x] Tool filter: gives each agent only its allowed tools (the server exposes all five; the client filters)
- [x] Test that an agent cannot call a tool outside its list

### Specialists

- [x] Log Analyst: instructions, only `get_pod_logs`, returns a `SpecialistReport`
- [x] Infrastructure Analyst: instructions, only `get_pod_status` and `get_kubernetes_events`, returns a `SpecialistReport`
- [x] Deployment Analyst: instructions, only the two deployment tools, returns a `SpecialistReport`
- [x] Run all three on scenario 1 and adjust the instructions until every finding cites an evidence id
- [x] The Deployment Analyst marks the `notification-service` deployment as `unrelated`
- [x] Run all three on scenario 2

### Day check

- [x] The MCP server exposes exactly five read-only tools
- [x] Each specialist returns a valid `SpecialistReport` for scenarios 1 and 2
- [x] Every finding cites at least one evidence id that exists in the ledger
- [x] No specialist can reach another specialist's tools

### Handover to Person A

- [ ] Everything pushed
- [ ] Handover note written: how to start the MCP server, how to run one specialist, how the ledger is used, the n8n and approval results, anything unfinished

---

## Day 3: Investigator, Reviewer and the graph (Person A)

**Goal:** the Reviewer can reject a diagnosis and the Investigator revises it.

### Start of day

- [ ] Read the Day 2 handover, pull, run one specialist on scenario 1

### Graph skeleton

- [x] Define the shared state: alert, findings, evidence ledger, current Investigator output, last Reviewer verdict, round counter
- [x] Make findings and evidence append to a list, so parallel specialists do not overwrite each other
- [x] Build the graph with stub nodes that return fixed answers, and run it end to end
- [x] Plug in the three real specialists, running in parallel

### Investigator

- [x] Write the Investigator: reads findings only, returns an `InvestigatorOutput`
- [x] Instructions tell it when to ask for more evidence instead of guessing
- [x] Routing: if `evidence_requests` is not empty, go to the named specialist, then back to the Investigator
- [x] Limit evidence requests (suggested: 3 per investigation) so the loop always ends
- [ ] On scenario 1 it asks for the diff of `dep-4816`

### Reviewer

- [x] Write the Reviewer: reads the evidence ledger and the Investigator's reasoning, returns a `ReviewerVerdict`
- [x] Give it a checklist: every claim cites evidence, the timeline is consistent, the false leads are ruled out
- [x] Routing: approved goes to the report; rejected goes back to the Investigator with the objection
- [x] Stop after 3 rejections with `review_status` set to `unresolved`
- [x] Plain-Python check that every cited evidence id exists; a missing id counts as a rejection
- [ ] Feed it a deliberately wrong diagnosis: it must reject

### Report

- [x] Build the final `IncidentReport` from the state
- [x] One function that takes an `Alert` and returns an `IncidentReport` (Day 4 calls this)
- [ ] Run scenarios 1 and 2 end to end and print the state after every step

### Day check

- [x] The graph runs from alert to `IncidentReport` on two scenarios
- [x] The evidence request loop works and stops
- [x] The review loop works and stops at 3 rounds
- [x] An invented evidence id is caught by code
- [ ] At least one run where the Reviewer rejects and the Investigator changes its answer

### Handover to Person B

- [ ] Everything pushed
- [ ] Handover note written: the one function to call, how long a run takes, a sample `IncidentReport` saved as JSON, anything unfinished

---

## Day 4: API and n8n, end to end (Person B)

**Goal:** one alert travels from the webhook to a GitHub issue.

### Start of day

- [ ] Read the Day 3 handover, pull, run one full investigation from Python

### API

- [x] FastAPI app in `backend/main.py` with `POST /api/incidents/investigate`
- [x] Validate the request with the `Alert` schema and return a clear error for a bad alert
- [x] Run the graph and return the `IncidentReport`
- [x] `GET /health` endpoint
- [x] Test with `curl` using `data/incidents/incident_001/alert.json`
- [x] Automated test of the endpoint
  - Start it with `uv run uvicorn backend.main:app --host 0.0.0.0 --port 8000` (`0.0.0.0` so n8n in Docker can reach it).
  - Result: scenarios 1 and 2 both returned an approved report with the right cause. One run takes **4 to 5 minutes** on Groq's free tier (mostly waiting on the rate limit), so set the n8n HTTP Request timeout to 10 minutes.
  - Errors are JSON with a `detail` sentence: 422 bad alert (plus `problems`, one per field), 404 unknown incident, 503 LLM not usable, 502 investigation failed.

### n8n workflow

- [ ] Webhook node receives the alert
- [ ] Validation node checks the required fields
- [ ] HTTP Request node calls `http://host.docker.internal:8000/api/incidents/investigate` (raise the timeout; an investigation takes a while)
- [ ] Approval step: send root cause, evidence and recommended actions with Approve / Reject, then wait
- [ ] On approval: create the GitHub issue with severity, service, root cause, evidence and action
- [ ] On rejection: set the incident status to rejected
- [ ] Handle the `unresolved` case: the message says no confident diagnosis was reached
- [ ] Export the workflow to `workflows/`

### End to end

- [ ] Run scenario 1 through the whole chain and fix what breaks
- [ ] Run one rejected approval and check no issue is created
- [ ] Send a bad alert (missing field) and check it is refused

### Day check

- [ ] Alert in, approval message out, GitHub issue created
- [ ] Rejecting creates no issue
- [ ] The workflow JSON is in the repository

**Behind schedule?** Drop the automatic GitHub issue and keep the approval message.

### Handover to Day 5

- [ ] Everything pushed
- [ ] Handover note written: how to start the API, how to import the workflow, how to trigger one run, anything unfinished

---

## Day 5: testing, README and demo (both, together)

**Goal:** the scenarios are tested, the documentation matches the code, the demo is recorded.

### Start of day

- [ ] Both pull and get the whole chain running on their own machine
- [ ] Finish anything left open from Days 1 to 4

### Testing

- [ ] Run every scenario and save each report
- [ ] Compare each report with its answer key: right cause, right evidence, false leads ruled out
- [ ] Write down what failed and why (wrong cause, fell for a false lead, missing evidence ids)
- [ ] Fix the instructions or the routing, then rerun
- [ ] Fill in the results table below

| Scenario | Correct cause | False leads ruled out | Review rounds | Notes |
|---|---|---|---|---|
| 1. Missing ConfigMap key | | | | |
| 2. Memory limit | | | | |
| 3. Wrong image tag | | | | |
| 4. Probe failure (optional) | | | | |
| 5. Missing Secret (optional) | | | | |

### Optional, only if testing is finished by midday

- [ ] Person A writes scenario 4 (wrong probe port or path) and its answer key
- [ ] Person B writes scenario 5 (Kubernetes Secret not found) and its answer key
- [ ] Run and record both

### README

- [ ] Update the alert example (it now has `fired_at` and a full pod name)
- [ ] Update the project structure to match the real folders
- [ ] Update the team split and the 5-day plan to match how the work was really done
- [ ] State how many scenarios exist and were tested
- [ ] Add setup instructions: `uv sync`, `.env`, `docker compose up -d`, how to start the API and the MCP server
- [ ] Add how to run one investigation and how to run the tests
- [ ] Add the results table from above, including failures
- [ ] Add the architecture diagram
- [ ] Replace "Person A and Person B" with your names
- [ ] Reread "What it is not" and "Future work" and correct anything that changed

### Demo

- [ ] Choose the scenario to show (best: one where the Reviewer rejects first)
- [ ] Rehearse once from alert to GitHub issue
- [ ] Record the demo
- [ ] Add the recording link to the README

### Day check

- [ ] Scenarios tested and the results recorded honestly
- [ ] README matches the code
- [ ] Demo recorded
- [ ] Everything committed and pushed

---

## If you fall behind

**Cut first:** scenarios 4 and 5, then the automatic GitHub issue.

**Never cut:**

- scenarios with a known cause
- the independent Reviewer
- read-only tools
- the human approval step
