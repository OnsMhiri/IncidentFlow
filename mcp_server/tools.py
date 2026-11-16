"""Plain Python tool functions for inspecting incident data.

These tools read simulated Kubernetes incident data from JSON files.
Each tool function requires an `incident_id` to locate the target incident folder.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
INCIDENTS_DIR = DATA_DIR / "incidents"


def resolve_incident_dir(incident_id: str | Path | None) -> Path:
    """Resolve an incident_id to its corresponding folder under data/incidents.

    Accepts formats such as:
    - Directory names: "incident_001", "incident_002"
    - Incident IDs: "INC-001", "INC-002"
    - Numeric strings: "1", "2"
    - Direct Path objects or existing directory paths

    Raises:
        ValueError: If incident_id is empty or None.
        FileNotFoundError: If no matching incident directory is found.
    """
    if not incident_id:
        raise ValueError("incident_id is required to locate the incident folder")

    # If it's already a Path or directory path on disk
    if isinstance(incident_id, Path) and incident_id.is_dir():
        return incident_id

    str_id = str(incident_id).strip()
    if not str_id:
        raise ValueError("incident_id is required to locate the incident folder")

    direct_path = Path(str_id)
    if direct_path.is_dir():
        return direct_path

    # Check exact match under INCIDENTS_DIR
    candidate = INCIDENTS_DIR / str_id
    if candidate.is_dir():
        return candidate

    # Check normalized folder name e.g. "inc_001" -> "incident_001"
    normalized = str_id.lower().replace("-", "_")
    candidate = INCIDENTS_DIR / normalized
    if candidate.is_dir():
        return candidate

    # Scan directories in INCIDENTS_DIR
    if INCIDENTS_DIR.is_dir():
        for inc_dir in sorted(INCIDENTS_DIR.iterdir()):
            if not inc_dir.is_dir():
                continue

            # Check if alert.json contains matching incident_id
            alert_file = inc_dir / "alert.json"
            if alert_file.is_file():
                try:
                    alert_data = json.loads(alert_file.read_text(encoding="utf-8"))
                    if alert_data.get("incident_id", "").strip().lower() == str_id.lower():
                        return inc_dir
                except Exception:
                    pass

            # Check digit matching (e.g. "INC-001" or "1" matching "incident_001")
            digits_input = "".join(filter(str.isdigit, str_id))
            digits_dir = "".join(filter(str.isdigit, inc_dir.name))
            if digits_input and digits_dir and int(digits_input) == int(digits_dir):
                return inc_dir

    raise FileNotFoundError(f"Incident directory not found for incident_id: '{incident_id}'")


def _load_json(incident_dir: Path, filename: str) -> dict[str, Any]:
    file_path = incident_dir / f"{filename}.json"
    if not file_path.is_file():
        raise FileNotFoundError(f"Required incident file not found: {file_path}")
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _parse_datetime(val: str | datetime) -> datetime:
    """Parse an ISO 8601 string or datetime into a UTC-aware datetime."""
    if isinstance(val, datetime):
        dt = val
    else:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def get_pod_logs(
    service: str,
    start: str | datetime | None = None,
    end: str | datetime | None = None,
    incident_id: str | None = None,
    pod: str | None = None,
) -> list[dict[str, Any]]:
    """Retrieve pod logs within an optional time window [start, end].

    Args:
        service: Name of the service (e.g. 'payment-api').
        start: Optional start timestamp (inclusive).
        end: Optional end timestamp (inclusive).
        incident_id: Target incident identifier (required).
        pod: Optional pod name filter.

    Returns:
        List of log line dictionaries matching the time window and service.
    """
    incident_dir = resolve_incident_dir(incident_id)
    data = _load_json(incident_dir, "pod_logs")

    if service and data.get("service") and data["service"] != service:
        return []

    lines = data.get("lines", [])
    start_dt = _parse_datetime(start) if start is not None else None
    end_dt = _parse_datetime(end) if end is not None else None

    filtered: list[dict[str, Any]] = []
    for line in lines:
        if pod and line.get("pod") != pod:
            continue
        ts_str = line.get("timestamp")
        if not ts_str:
            continue
        line_dt = _parse_datetime(ts_str)
        if start_dt is not None and line_dt < start_dt:
            continue
        if end_dt is not None and line_dt > end_dt:
            continue
        filtered.append(line)

    return filtered


def get_pod_status(
    namespace: str,
    pod_name: str,
    incident_id: str | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Retrieve the status for a specific pod.

    Args:
        namespace: Kubernetes namespace (e.g. 'production').
        pod_name: Full pod name.
        incident_id: Target incident identifier (required).
        raise_on_error: If True, raise ValueError instead of returning an error dict.

    Returns:
        Pod status dictionary if found, or an error dictionary.
    """
    incident_dir = resolve_incident_dir(incident_id)
    data = _load_json(incident_dir, "pod_status")

    if namespace and data.get("namespace") and data["namespace"] != namespace:
        err = {"error": f"Namespace '{namespace}' not found"}
        if raise_on_error:
            raise ValueError(err["error"])
        return err

    for pod in data.get("pods", []):
        if pod.get("pod_name") == pod_name:
            return pod

    err = {"error": f"Pod '{pod_name}' not found in namespace '{namespace}'"}
    if raise_on_error:
        raise ValueError(err["error"])
    return err


def get_kubernetes_events(
    namespace: str,
    incident_id: str | None = None,
) -> list[dict[str, Any]]:
    """Retrieve Kubernetes events for the specified namespace.

    Args:
        namespace: Kubernetes namespace (e.g. 'production').
        incident_id: Target incident identifier (required).

    Returns:
        List of event dictionaries.
    """
    incident_dir = resolve_incident_dir(incident_id)
    data = _load_json(incident_dir, "events")

    if namespace and data.get("namespace") and data["namespace"] != namespace:
        return []

    return data.get("events", [])


def get_deployment_history(
    service: str | None = None,
    incident_id: str | None = None,
) -> list[dict[str, Any]]:
    """Retrieve deployment history.

    Returns the whole namespace when no service is given, so unrelated
    deployments are visible.

    Args:
        service: Optional service name. If omitted or None, returns all deployments.
        incident_id: Target incident identifier (required).

    Returns:
        List of deployment dictionaries.
    """
    # Guard against accidental positional incident_id when service is None
    if service and (service.startswith("INC-") or service.startswith("incident_")) and incident_id is None:
        incident_id = service
        service = None

    incident_dir = resolve_incident_dir(incident_id)
    data = _load_json(incident_dir, "deployments")

    deployments = data.get("deployments", [])
    if not service:
        return deployments

    return [d for d in deployments if d.get("service") == service]


def get_deployment_diff(
    deployment_id: str,
    incident_id: str | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Retrieve the diff for a specific deployment.

    Args:
        deployment_id: Deployment identifier (e.g. 'dep-4816').
        incident_id: Target incident identifier (required).
        raise_on_error: If True, raise ValueError instead of returning an error dict.

    Returns:
        Deployment diff dictionary if found, or an error dictionary.
    """
    incident_dir = resolve_incident_dir(incident_id)
    data = _load_json(incident_dir, "deployment_diffs")

    for diff in data.get("diffs", []):
        if diff.get("deployment_id") == deployment_id:
            return diff

    err = {"error": f"Deployment '{deployment_id}' not found"}
    if raise_on_error:
        raise ValueError(err["error"])
    return err


def get_alert(incident_id: str | None = None) -> dict[str, Any]:
    """Convenience helper to read the incident alert.

    Args:
        incident_id: Target incident identifier (required).
    """
    incident_dir = resolve_incident_dir(incident_id)
    return _load_json(incident_dir, "alert")
