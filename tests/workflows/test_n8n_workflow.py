"""The n8n workflow file is consistent: no network, no n8n needed.

The real behaviour (webhook, approval email, GitHub issue) was checked by hand
against a running n8n; these tests catch a broken export or a renamed node."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = json.loads((ROOT / "workflows" / "incident_flow.json").read_text())
NODES = {n["name"]: n for n in WORKFLOW["nodes"]}
TEXT = json.dumps(WORKFLOW)


def test_id_matches_the_publish_command_in_the_import_script():
    assert WORKFLOW["id"] == "IncidentFlowMain"
    assert f"--id={WORKFLOW['id']}" in (ROOT / "workflows" / "import.sh").read_text()
    assert "/workflows/import.sh" in (ROOT / "docker-compose.yml").read_text()


def test_node_names_are_unique():
    assert len(NODES) == len(WORKFLOW["nodes"])


def test_every_connection_points_to_a_real_node():
    for source, outputs in WORKFLOW["connections"].items():
        assert source in NODES
        for branch in outputs["main"]:
            for target in branch:
                assert target["node"] in NODES, f"{source} -> {target['node']}"


def test_every_node_but_the_trigger_is_reached():
    targets = {t["node"] for o in WORKFLOW["connections"].values() for b in o["main"] for t in b}
    assert set(NODES) - targets == {"Alert webhook"}


def test_expressions_only_reference_existing_nodes():
    for name in re.findall(r"\$\('([^']+)'\)", TEXT):
        assert name in NODES, name


def test_the_api_is_called_on_the_investigate_endpoint_with_a_long_timeout():
    call = NODES["Run investigation"]["parameters"]
    assert call["url"].endswith("/api/incidents/investigate")
    assert call["options"]["timeout"] >= 600_000  # a run takes 4 to 5 minutes


def test_http_failures_go_to_the_failure_branch_instead_of_stopping_the_run():
    for name in ["Run investigation", "Create GitHub issue"]:
        assert NODES[name]["onError"] == "continueRegularOutput"
        assert NODES[name]["parameters"]["options"]["response"]["response"]["neverError"] is True


def test_email_nodes_use_the_imported_smtp_credential():
    credential = json.loads((ROOT / "workflows" / "credentials" / "mailpit_smtp.json").read_text())
    emails = [n for n in WORKFLOW["nodes"] if n["type"] == "n8n-nodes-base.emailSend"]
    assert emails
    for node in emails:
        assert node["credentials"]["smtp"]["id"] == credential["id"]


@pytest.mark.parametrize("var", sorted(set(re.findall(r"\$env\.([A-Z_]+)", TEXT))))
def test_every_setting_the_workflow_reads_is_documented_and_passed_to_n8n(var):
    assert re.search(rf"^#?\s*{var}=", (ROOT / ".env.example").read_text(), re.M), var
    assert f"{var}:" in (ROOT / "docker-compose.yml").read_text(), var
