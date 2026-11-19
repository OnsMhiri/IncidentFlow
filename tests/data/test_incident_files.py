"""Checks that every hand-written scenario is complete and consistent.
Run with: .venv/bin/python -m pytest"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from agents.schemas import Alert

DATA = Path(__file__).resolve().parents[2] / "data"
INCIDENTS = sorted(p for p in (DATA / "incidents").iterdir() if p.is_dir())
FILES = ["alert", "pod_logs", "pod_status", "events", "deployments", "deployment_diffs"]


def load(incident: Path, name: str):
    return json.loads((incident / f"{name}.json").read_text())


@pytest.mark.parametrize("incident", INCIDENTS, ids=lambda p: p.name)
class TestIncident:
    def test_all_files_parse(self, incident):
        for name in FILES:
            load(incident, name)

    def test_alert_matches_schema_and_pod_exists(self, incident):
        alert = Alert.model_validate(load(incident, "alert"))
        pods = [p["pod_name"] for p in load(incident, "pod_status")["pods"]]
        assert alert.pod in pods

    def test_every_deployment_has_a_diff(self, incident):
        ids = {d["deployment_id"] for d in load(incident, "deployments")["deployments"]}
        diff_ids = {d["deployment_id"] for d in load(incident, "deployment_diffs")["diffs"]}
        assert ids == diff_ids

    def test_logs_are_in_time_order(self, incident):
        stamps = [datetime.fromisoformat(line["timestamp"]) for line in load(incident, "pod_logs")["lines"]]
        assert stamps == sorted(stamps)

    def test_has_a_distractor_deployment(self, incident):
        alert = load(incident, "alert")
        services = {d["service"] for d in load(incident, "deployments")["deployments"]}
        assert services - {alert["service"]}, "add a deployment of an unrelated service"

    def test_ground_truth_is_separate_and_consistent(self, incident):
        assert not list(incident.glob("*ground*")), "ground truth must not sit next to agent data"
        truth = json.loads((DATA / "ground_truth" / f"{incident.name}.json").read_text())
        assert truth["incident_id"] == load(incident, "alert")["incident_id"]
        assert truth["distractors"]
        culprit = truth["root_cause"].get("culprit_deployment_id")
        if culprit:
            ids = {d["deployment_id"] for d in load(incident, "deployments")["deployments"]}
            assert culprit in ids
