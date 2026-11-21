"""The one function the API calls: an Alert in, an IncidentReport out.

    report = await investigate(alert)

Needs GROQ_API_KEY in the environment (load .env before calling)."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from groq import AsyncGroq

from agents.llm import DEFAULT_MODEL, Log
from agents.schemas import Alert, IncidentReport
from agents.toolbox import IncidentToolbox
from graph.team import LiveTeam
from graph.workflow import build_graph

OnStep = Callable[[str, dict[str, Any]], None]


async def investigate(
    alert: Alert,
    *,
    client: AsyncGroq | None = None,
    model: str | None = None,
    log: Log = lambda _: None,
    on_step: OnStep = lambda node, update: None,
) -> IncidentReport:
    """Run the whole investigation. `on_step(node, update)` is called after every
    graph step with what that node changed in the state."""
    client = client or AsyncGroq(max_retries=0)  # rate-limit retries are done in agents/llm.py
    model = model or os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    async with IncidentToolbox(alert.incident_id) as toolbox:
        app = build_graph(LiveTeam(toolbox, client, model, log), log)
        return await run_graph(app, alert, on_step)


async def run_graph(app, alert: Alert, on_step: OnStep = lambda node, update: None) -> IncidentReport:
    report = None
    async for step in app.astream({"alert": alert}, {"recursion_limit": 50}, stream_mode="updates"):
        for node, update in step.items():
            on_step(node, update or {})
            if update and "report" in update:
                report = update["report"]
    if report is None:
        raise RuntimeError("the investigation ended without a report")
    return report
