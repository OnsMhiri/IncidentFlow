"""How each tool function behaves: filters, arguments and error handling.

Uses scenario 1 as test data. What each scenario must contain is checked in
test_scenarios.py."""

from datetime import datetime, timezone
import pytest

from mcp_server.tools import (
    get_deployment_diff,
    get_deployment_history,
    get_kubernetes_events,
    get_pod_logs,
    get_pod_status,
    resolve_incident_dir,
)


def test_resolve_incident_dir():
    # Resolves by folder name
    dir1 = resolve_incident_dir("incident_001")
    assert dir1.is_dir()
    assert dir1.name == "incident_001"

    # Resolves by incident_id from alert.json
    dir2 = resolve_incident_dir("INC-001")
    assert dir2 == dir1

    # Case insensitive
    dir3 = resolve_incident_dir("inc-001")
    assert dir3 == dir1

    # Missing / None incident_id raises ValueError
    with pytest.raises(ValueError, match="incident_id is required"):
        resolve_incident_dir(None)

    with pytest.raises(ValueError, match="incident_id is required"):
        resolve_incident_dir("")

    # Non-existent incident raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        resolve_incident_dir("non_existent_incident_999")


class TestGetPodLogs:
    def test_missing_incident_id_raises_value_error(self):
        with pytest.raises(ValueError, match="incident_id is required"):
            get_pod_logs("payment-api")

    def test_returns_all_lines_when_window_not_specified(self):
        lines = get_pod_logs("payment-api", incident_id="INC-001")
        assert len(lines) > 0
        assert all(line["container"] == "payment-api" for line in lines)

    def test_filters_by_time_window(self):
        # In incident_001, the crashing pod starts at 13:58:21Z and 13:58:33Z
        start = "2026-11-12T13:58:20Z"
        end = "2026-11-12T13:58:35Z"
        lines = get_pod_logs("payment-api", start=start, end=end, incident_id="INC-001")

        assert len(lines) > 0
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)

        for line in lines:
            line_dt = datetime.fromisoformat(line["timestamp"])
            assert start_dt <= line_dt <= end_dt

        # Ensure it captured the fatal configuration error
        messages = [line["message"] for line in lines]
        assert any("PSP_API_URL is not set" in msg for msg in messages)

    def test_filters_with_datetime_objects(self):
        start = datetime(2026, 11, 12, 13, 58, 20, tzinfo=timezone.utc)
        end = datetime(2026, 11, 12, 13, 58, 35, tzinfo=timezone.utc)
        lines = get_pod_logs("payment-api", start=start, end=end, incident_id="incident_001")
        assert len(lines) > 0

    def test_window_with_no_matches_returns_empty_list(self):
        lines = get_pod_logs(
            "payment-api",
            start="2020-01-01T00:00:00Z",
            end="2020-01-01T01:00:00Z",
            incident_id="INC-001",
        )
        assert lines == []

    def test_unrelated_service_returns_empty_list(self):
        lines = get_pod_logs("non-existent-service", incident_id="INC-001")
        assert lines == []


class TestGetPodStatus:
    def test_missing_incident_id_raises_value_error(self):
        with pytest.raises(ValueError, match="incident_id is required"):
            get_pod_status("production", "payment-api-7d89f6c5b4-q8x2m")

    def test_returns_existing_pod(self):
        pod = get_pod_status("production", "payment-api-7d89f6c5b4-q8x2m", incident_id="INC-001")
        assert isinstance(pod, dict)
        assert pod["pod_name"] == "payment-api-7d89f6c5b4-q8x2m"
        assert pod["status"] == "CrashLoopBackOff"
        assert pod["restart_count"] == 6
        assert pod["ready"] is False
        assert pod["last_termination"]["exit_code"] == 1
        assert "configmap/payment-api-config" in pod["env_from"]

    def test_returns_clear_error_for_non_existent_pod(self):
        result = get_pod_status("production", "non-existent-pod", incident_id="INC-001")
        assert "error" in result
        assert "non-existent-pod" in result["error"]

    def test_returns_clear_error_for_wrong_namespace(self):
        result = get_pod_status("staging", "payment-api-7d89f6c5b4-q8x2m", incident_id="INC-001")
        assert "error" in result
        assert "staging" in result["error"]

    def test_raise_on_error_raises_value_error(self):
        with pytest.raises(ValueError, match="non-existent-pod"):
            get_pod_status(
                "production",
                "non-existent-pod",
                incident_id="INC-001",
                raise_on_error=True,
            )


class TestGetKubernetesEvents:
    def test_missing_incident_id_raises_value_error(self):
        with pytest.raises(ValueError, match="incident_id is required"):
            get_kubernetes_events("production")

    def test_returns_events_for_namespace(self):
        events = get_kubernetes_events("production", incident_id="INC-001")
        assert isinstance(events, list)
        assert len(events) > 0
        reasons = [e["reason"] for e in events]
        assert "BackOff" in reasons
        assert "Pulling" in reasons

    def test_returns_empty_for_unknown_namespace(self):
        events = get_kubernetes_events("unknown-namespace", incident_id="INC-001")
        assert events == []


class TestGetDeploymentHistory:
    def test_missing_incident_id_raises_value_error(self):
        with pytest.raises(ValueError, match="incident_id is required"):
            get_deployment_history()

    def test_returns_whole_namespace_when_no_service_given(self):
        # When no service is given, returns all deployments in the namespace,
        # ensuring unrelated deployments (notification-service) are visible.
        history = get_deployment_history(incident_id="INC-001")
        assert len(history) == 3
        services = {d["service"] for d in history}
        assert "payment-api" in services
        assert "notification-service" in services

    def test_returns_only_matching_service(self):
        history = get_deployment_history("payment-api", incident_id="INC-001")
        assert len(history) == 2
        assert all(d["service"] == "payment-api" for d in history)
        dep_ids = [d["deployment_id"] for d in history]
        assert "dep-4809" in dep_ids
        assert "dep-4816" in dep_ids

        history_notif = get_deployment_history("notification-service", incident_id="INC-001")
        assert len(history_notif) == 1
        assert history_notif[0]["deployment_id"] == "dep-4817"

    def test_returns_empty_for_unknown_service(self):
        history = get_deployment_history("unknown-service", incident_id="INC-001")
        assert history == []


class TestGetDeploymentDiff:
    def test_missing_incident_id_raises_value_error(self):
        with pytest.raises(ValueError, match="incident_id is required"):
            get_deployment_diff("dep-4816")

    def test_returns_diff_for_known_id(self):
        diff = get_deployment_diff("dep-4816", incident_id="INC-001")
        assert isinstance(diff, dict)
        assert diff["deployment_id"] == "dep-4816"
        assert diff["service"] == "payment-api"
        # Verify the key configuration change
        changes = diff["changes"]
        removed = [c for c in changes if c.get("change") == "removed"]
        assert any(c["field"] == "data.PSP_API_URL" for c in removed)
        added = [c for c in changes if c.get("change") == "added"]
        assert any(c["field"] == "data.PAYMENT_PROVIDER_URL" for c in added)

    def test_returns_clear_error_for_unknown_id(self):
        result = get_deployment_diff("dep-unknown-9999", incident_id="INC-001")
        assert "error" in result
        assert "dep-unknown-9999" in result["error"]

    def test_raise_on_error_raises_value_error(self):
        with pytest.raises(ValueError, match="dep-unknown-9999"):
            get_deployment_diff("dep-unknown-9999", incident_id="INC-001", raise_on_error=True)
