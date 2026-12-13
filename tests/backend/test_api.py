"""The HTTP API with a stub investigation: no LLM, no network.

Covers the Day 4 API checks: a good alert returns an IncidentReport, a bad alert
is refused with a clear message, and failures become readable errors."""

import json

import httpx
import groq
import pytest
from fastapi.testclient import TestClient

from agents.llm import AgentFailed
from agents.schemas import Alert, Evidence, Finding, Hypothesis, IncidentReport
from backend.main import app, get_investigate
from mcp_server.tools import INCIDENTS_DIR, get_alert

URL = "/api/incidents/investigate"
ALERT = get_alert("INC-001")


def report_for(alert: Alert) -> IncidentReport:
    evidence = Evidence(id="EV-001", tool="get_deployment_diff", arguments={"deployment_id": "dep-4816"},
                        collected_by="deployment_analyst", result={"ok": True})
    return IncidentReport(
        incident_id=alert.incident_id, service=alert.service, namespace=alert.namespace, severity=alert.severity,
        review_status="approved", review_rounds=1, root_cause="dep-4816 removed PSP_API_URL",
        confirmed_facts=[Finding(statement="dep-4816 renamed a key", evidence_ids=["EV-001"], relevance="related")],
        hypotheses=[Hypothesis(root_cause="dep-4816 removed PSP_API_URL", supporting_evidence_ids=["EV-001"], confidence="high")],
        recommended_actions=["roll back dep-4816"], evidence=[evidence],
    )


@pytest.fixture
def client():
    """client.calls lists the alerts that reached the investigation;
    set client.error to make the investigation raise instead."""
    test_client = TestClient(app)
    test_client.calls, test_client.error = [], None

    async def stub(alert: Alert) -> IncidentReport:
        test_client.calls.append(alert)
        if test_client.error:
            raise test_client.error
        return report_for(alert)

    app.dependency_overrides[get_investigate] = lambda: stub
    yield test_client
    app.dependency_overrides.clear()


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_good_alert_returns_an_incident_report(client):
    response = client.post(URL, json=ALERT)
    assert response.status_code == 200
    report = IncidentReport.model_validate(response.json())  # the body is a full, valid report
    assert report.incident_id == "INC-001"
    assert report.review_status == "approved"
    assert report.root_cause == "dep-4816 removed PSP_API_URL"
    assert [a.incident_id for a in client.calls] == ["INC-001"]


def test_the_alert_file_on_disk_is_accepted_as_is(client):
    body = (INCIDENTS_DIR / "incident_001" / "alert.json").read_text()
    response = client.post(URL, content=body, headers={"content-type": "application/json"})
    assert response.status_code == 200


@pytest.mark.parametrize("field", ["incident_id", "service", "namespace", "pod", "alert", "severity", "fired_at"])
def test_missing_field_is_refused_and_named(client, field):
    bad = {k: v for k, v in ALERT.items() if k != field}
    response = client.post(URL, json=bad)
    assert response.status_code == 422
    body = response.json()
    assert body["detail"] == "The alert is not valid."
    assert any(p.startswith(f"{field}:") for p in body["problems"])
    assert client.calls == []  # nothing was investigated


def test_bad_date_is_refused(client):
    response = client.post(URL, json={**ALERT, "fired_at": "yesterday"})
    assert response.status_code == 422
    assert any(p.startswith("fired_at:") for p in response.json()["problems"])


def test_body_that_is_not_json_is_refused(client):
    response = client.post(URL, content="not json", headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"] == "The alert is not valid."


@pytest.mark.parametrize("incident_id", ["INC-999", "nothing-here", "/etc", "..", "data"])
def test_unknown_incident_is_a_404(client, incident_id):
    response = client.post(URL, json={**ALERT, "incident_id": incident_id})
    assert response.status_code == 404
    assert incident_id in response.json()["detail"]
    assert client.calls == []


def test_failed_investigation_is_a_502_with_the_reason(client):
    client.error = AgentFailed("investigator did not produce a valid answer after 3 attempts")
    response = client.post(URL, json=ALERT)
    assert response.status_code == 502
    assert "investigator did not produce a valid answer" in response.json()["detail"]


def groq_error(kind, status):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return kind("nope", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize("error, words", [
    (groq_error(groq.AuthenticationError, 401), "key was rejected"),
    (groq_error(groq.RateLimitError, 429), "Rate limited"),
])
def test_llm_problems_are_a_503(client, error, words):
    client.error = error
    response = client.post(URL, json=ALERT)
    assert response.status_code == 503
    assert words in response.json()["detail"]


def test_other_groq_refusal_is_a_502_without_the_raw_groq_message(client):
    client.error = groq_error(groq.APIStatusError, 413)
    response = client.post(URL, json=ALERT)
    assert response.status_code == 502
    assert response.json()["detail"] == "Groq refused a request (HTTP 413). The API log has the details."


def test_missing_api_key_is_a_503_before_anything_runs(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = TestClient(app).post(URL, json=ALERT)  # the real investigation, not the stub
    assert response.status_code == 503
    assert "GROQ_API_KEY is not set" in response.json()["detail"]


def test_openapi_describes_the_report():
    schema = TestClient(app).get("/openapi.json").json()
    ok = schema["paths"][URL]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert ok["$ref"].endswith("/IncidentReport")
    assert json.dumps(schema)  # serialisable
