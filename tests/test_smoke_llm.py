"""The LLM smoke test script, run against a fake Groq client.

No network and no API key needed. The real call is:
    uv run python scripts/smoke_test_llm.py"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import smoke_test_llm as smoke  # noqa: E402

LOG_ARGS = {"service": "payment-api", "start": "2026-11-12T13:40:00Z", "end": "2026-11-12T14:12:30Z"}
GOOD_FINDING = {"statement": "PSP_API_URL is not set at startup", "evidence_ids": ["EV-001"], "relevance": "related"}


def reply(content=None, tool_calls=None):
    """One chat completion, shaped like the Groq SDK response."""
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def tool_call(arguments, name="get_pod_logs", call_id="call_1"):
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


@pytest.fixture
def fake_groq(monkeypatch):
    """Make groq.Groq() return a client that plays back the given replies in order."""

    def install(*replies):
        queue = iter(replies)
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: next(queue))))
        monkeypatch.setattr(smoke.groq, "Groq", lambda: client)

    return install


class TestInvestigate:
    def test_valid_finding_citing_the_tool_result(self, fake_groq):
        fake_groq(reply(tool_calls=[tool_call(LOG_ARGS)]), reply("done"), reply(json.dumps(GOOD_FINDING)))
        finding, ledger = smoke.investigate("INC-001", "fake-model")
        assert finding.evidence_ids == ["EV-001"]
        assert ledger.ids() == {"EV-001"}
        assert ledger.items[0].arguments == LOG_ARGS

    def test_invalid_json_gets_one_retry(self, fake_groq):
        fake_groq(
            reply(tool_calls=[tool_call(LOG_ARGS)]),
            reply("done"),
            reply('{"statement": "missing fields"}'),
            reply(json.dumps(GOOD_FINDING)),
        )
        finding, _ = smoke.investigate("INC-001", "fake-model")
        assert finding.relevance == "related"

    def test_two_invalid_answers_fail(self, fake_groq):
        fake_groq(reply(tool_calls=[tool_call(LOG_ARGS)]), reply("done"), reply("{}"), reply("{}"))
        with pytest.raises(RuntimeError, match="valid Finding"):
            smoke.investigate("INC-001", "fake-model")

    def test_invented_evidence_id_is_caught(self, fake_groq):
        invented = dict(GOOD_FINDING, evidence_ids=["EV-009"])
        fake_groq(reply(tool_calls=[tool_call(LOG_ARGS)]), reply("done"), reply(json.dumps(invented)))
        with pytest.raises(RuntimeError, match="EV-009"):
            smoke.investigate("INC-001", "fake-model")

    def test_answer_without_tool_call_is_caught(self, fake_groq):
        fake_groq(reply("It is probably the config"))
        with pytest.raises(RuntimeError, match="never called get_pod_logs"):
            smoke.investigate("INC-001", "fake-model")


class TestRunTool:
    def test_records_evidence_and_returns_its_id(self):
        ledger = smoke.EvidenceLedger()
        result = smoke.run_tool(tool_call(LOG_ARGS), "INC-001", ledger)
        assert result["role"] == "tool"
        assert json.loads(result["content"])["evidence_id"] == "EV-001"
        assert ledger.items[0].collected_by == "log_analyst"

    def test_broken_arguments_return_an_error_to_the_model(self):
        ledger = smoke.EvidenceLedger()
        result = smoke.run_tool(tool_call("{not json"), "INC-001", ledger)
        assert result["content"].startswith("Error")
        assert not ledger.items

    def test_unknown_tool_is_refused(self):
        result = smoke.run_tool(tool_call({}, name="get_pod_status"), "INC-001", smoke.EvidenceLedger())
        assert "unknown tool" in result["content"]
