"""Each scenario gives the evidence its answer key expects, through the tools.

If one of these fails after editing a scenario, the agents may no longer be able
to find the root cause. Check data/ground_truth/ before changing the test."""

import pytest

from mcp_server.tools import (
    get_alert,
    get_deployment_diff,
    get_deployment_history,
    get_kubernetes_events,
    get_pod_logs,
    get_pod_status,
)

INCIDENTS = ["INC-001", "INC-002", "INC-003"]


@pytest.mark.parametrize("incident_id", INCIDENTS)
def test_every_tool_answers_for_the_alerting_pod(incident_id):
    alert = get_alert(incident_id)
    assert "error" not in get_pod_status(alert["namespace"], alert["pod"], incident_id=incident_id)
    assert get_kubernetes_events(alert["namespace"], incident_id=incident_id)
    assert get_pod_logs(alert["service"], end=alert["fired_at"], incident_id=incident_id)
    history = get_deployment_history(alert["service"], incident_id=incident_id)
    assert history
    assert "error" not in get_deployment_diff(history[-1]["deployment_id"], incident_id=incident_id)


class TestScenario1MissingConfigMapKey:
    INC = "INC-001"
    POD = "payment-api-7d89f6c5b4-q8x2m"

    def test_logs_show_missing_variable(self):
        lines = get_pod_logs("payment-api", incident_id=self.INC, pod=self.POD)
        assert any("PSP_API_URL is not set" in line["message"] for line in lines)

    def test_pod_exits_with_error_not_oom(self):
        pod = get_pod_status("production", self.POD, incident_id=self.INC)
        assert pod["last_termination"]["reason"] == "Error"
        assert pod["last_termination"]["exit_code"] == 1

    def test_diff_shows_renamed_key(self):
        changes = get_deployment_diff("dep-4816", incident_id=self.INC)["changes"]
        assert {"data.PSP_API_URL", "data.PAYMENT_PROVIDER_URL"} <= {c["field"] for c in changes}

    def test_unrelated_deployment_is_visible(self):
        services = {d["service"] for d in get_deployment_history(incident_id=self.INC)}
        assert "notification-service" in services




class TestScenario2MemoryLimit:
    INC = "INC-002"
    POD = "order-service-6c9f7d8b5d-wq4rz"

    def test_pod_status_shows_oom_kill_and_lower_limit(self):
        pod = get_pod_status("production", self.POD, incident_id=self.INC)
        assert pod["status"] == "CrashLoopBackOff"
        assert pod["last_termination"]["reason"] == "OOMKilled"
        assert pod["last_termination"]["exit_code"] == 137
        assert pod["resources"]["limits"]["memory"] == "384Mi"

    def test_logs_of_new_pod_stop_during_cache_warmup(self):
        lines = get_pod_logs("order-service", incident_id=self.INC, pod=self.POD)
        assert lines, "the new pod must have log lines"
        assert all(line["level"] != "FATAL" for line in lines)
        assert sum("starting version=3.4.1" in line["message"] for line in lines) == 7

    def test_events_include_node_pressure_distractor(self):
        reasons = {e["reason"] for e in get_kubernetes_events("production", incident_id=self.INC)}
        assert {"BackOff", "Evicted", "NodeHasInsufficientMemory"} <= reasons

    def test_history_and_diff_show_the_limit_change(self):
        ids = [d["deployment_id"] for d in get_deployment_history(incident_id=self.INC)]
        assert ids == ["dep-5198", "dep-5229", "dep-5231"]
        diff = get_deployment_diff("dep-5231", incident_id=self.INC)
        limit = next(c for c in diff["changes"] if c["field"].endswith("limits.memory"))
        assert (limit["old"], limit["new"]) == ("1Gi", "384Mi")


class TestScenario3WrongImageTag:
    INC = "INC-003"
    POD = "cart-api-58d6b9c7f4-zt8vn"

    def test_pod_status_is_vague(self):
        pod = get_pod_status("production", self.POD, incident_id=self.INC)
        assert pod["status"] == "ImagePullBackOff"
        assert pod["restart_count"] == 0
        assert "not found" not in pod["waiting"]["message"]

    def test_new_pod_has_no_logs(self):
        assert get_pod_logs("cart-api", incident_id=self.INC, pod=self.POD) == []
        assert get_pod_logs("cart-api", incident_id=self.INC)

    def test_events_show_not_found(self):
        events = get_kubernetes_events("production", incident_id=self.INC)
        assert any("code = NotFound" in e["message"] and "v3.10.0" in e["message"] for e in events)

    def test_diff_shows_v_prefixed_tag(self):
        diff = get_deployment_diff("dep-6141", incident_id=self.INC)
        image = next(c for c in diff["changes"] if c["field"].endswith(".image"))
        assert image["new"].endswith(":v3.10.0")
        assert image["old"].endswith(":3.9.2")
        assert get_deployment_history("cart-api", incident_id=self.INC)[-1]["deployment_id"] == "dep-6141"
