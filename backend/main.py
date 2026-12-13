"""The HTTP API that n8n calls: an Alert in, an IncidentReport out.

    uv run uvicorn backend.main:app --host 0.0.0.0 --port 8000

    GET  /health                       -> {"status": "ok", ...}
    POST /api/incidents/investigate    -> IncidentReport (JSON)

`--host 0.0.0.0` is needed so n8n, which runs in Docker, can reach the API at
http://host.docker.internal:8000. An investigation takes a few minutes, so raise
the timeout of whatever calls it.

Every error is JSON with a `detail` sentence that says what went wrong:
    422  the alert is not valid (also lists the `problems`, one per field)
    404  there is no data for that incident_id
    503  the LLM cannot be used right now (no key, key rejected, rate limited)
    502  the investigation started but did not finish

Needs GROQ_API_KEY in .env; GROQ_MODEL is optional.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import groq
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from agents.llm import DEFAULT_MODEL
from agents.schemas import Alert, IncidentReport
from graph.investigate import investigate
from mcp_server.tools import INCIDENTS_DIR, resolve_incident_dir

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn console

Investigate = Callable[[Alert], Awaitable[IncidentReport]]

app = FastAPI(
    title="IncidentFlow",
    description="Investigates a simulated Kubernetes incident and returns a reviewed report.",
)


async def live_investigation(alert: Alert) -> IncidentReport:
    """The real thing: specialists, Investigator and Reviewer on Groq."""
    if not os.environ.get("GROQ_API_KEY"):
        raise HTTPException(503, "GROQ_API_KEY is not set. Put it in .env and restart the API.")
    return await investigate(alert, log=log.info)


def get_investigate() -> Investigate:
    """Tests replace this to run the endpoint without an LLM."""
    return live_investigation


def require_known_incident(alert: Alert) -> None:
    """The tools read data/incidents/<incident>; refuse an id that has no folder there."""
    try:
        folder = resolve_incident_dir(alert.incident_id).resolve()
    except (FileNotFoundError, ValueError):
        folder = None
    if folder is None or folder.parent != INCIDENTS_DIR.resolve():
        raise HTTPException(404, f"No incident data for incident_id '{alert.incident_id}'.")


@app.exception_handler(RequestValidationError)
async def invalid_alert(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Say which fields of the alert are wrong, in plain words."""
    problems = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"] if part != "body")
        problems.append(f"{field}: {error['msg']}" if field else error["msg"])
    return JSONResponse(status_code=422, content={"detail": "The alert is not valid.", "problems": problems})


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "model": os.environ.get("GROQ_MODEL") or DEFAULT_MODEL,
        "llm_key_set": bool(os.environ.get("GROQ_API_KEY")),
    }


@app.post("/api/incidents/investigate")
async def investigate_incident(
    alert: Alert, run: Annotated[Investigate, Depends(get_investigate)]
) -> IncidentReport:
    require_known_incident(alert)
    log.info(f"{alert.incident_id}: investigating {alert.alert} on {alert.pod}")
    try:
        report = await run(alert)
    except HTTPException:
        raise
    except groq.AuthenticationError:
        raise HTTPException(503, "The Groq API key was rejected. Check GROQ_API_KEY in .env.")
    except groq.RateLimitError:
        raise HTTPException(503, "Rate limited by Groq even after retries. Wait a minute and try again.")
    except groq.APIConnectionError:
        raise HTTPException(503, "Cannot reach Groq. Check the network and try again.")
    except groq.APIStatusError as exc:  # for example 413: one request was too large for the model
        log.exception(f"{alert.incident_id}: Groq refused a request")
        raise HTTPException(502, f"Groq refused a request (HTTP {exc.status_code}). The API log has the details.")
    except Exception as exc:  # anything else: the investigation itself broke
        log.exception(f"{alert.incident_id}: investigation failed")
        raise HTTPException(502, f"The investigation did not finish: {exc}")
    log.info(f"{alert.incident_id}: {report.review_status} after {report.review_rounds} review round(s)")
    return report
