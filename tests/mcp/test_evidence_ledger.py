"""The evidence ledger (agents/evidence.py).

The secretary: every tool result gets an EV id from code, never from the model."""

from agents.evidence import EvidenceLedger


def test_ids_are_sequential_and_remember_the_collector(with_toolbox):
    async def check(toolbox):
        first = await toolbox.call("log_analyst", "get_pod_logs", {"service": "payment-api"})
        second = await toolbox.call("deployment_analyst", "get_deployment_diff", {"deployment_id": "dep-4816"})
        return toolbox.ledger, first, second

    ledger, first, second = with_toolbox("INC-001", check)
    assert (first.id, second.id) == ("EV-001", "EV-002")
    assert first.collected_by == "log_analyst"
    assert ledger.ids("deployment_analyst") == {"EV-002"}
    assert ledger.get("EV-002").arguments == {"deployment_id": "dep-4816"}


def test_unknown_ids_catches_invented_and_borrowed_evidence():
    ledger = EvidenceLedger()
    ledger.record("get_pod_logs", {}, "log_analyst", [])
    assert ledger.unknown_ids(["EV-001", "EV-007"]) == ["EV-007"]                         # invented
    assert ledger.unknown_ids(["EV-001"], collected_by="deployment_analyst") == ["EV-001"]  # someone else's
