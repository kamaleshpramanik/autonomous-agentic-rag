"""Tests for the agent loop's tool dispatch, with Bedrock and Lambda stubbed out.

    python -m pytest tests
"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.setdefault("BUCKET_NAME", "test-kb")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambdas" / "agent_orchestrator"))
import agent_loop  # noqa: E402
from severity import classify_severity  # noqa: E402


def _workflow_call(tool_use_id, summary, severity="P1"):
    return {"toolUse": {
        "toolUseId": tool_use_id,
        "name": "execute_background_workflow",
        "input": {"workflow_type": "create_incident_audit", "severity": severity, "summary": summary},
    }}


def _classify_call(tool_use_id="c", outage=True, **facts):
    return {"toolUse": {
        "toolUseId": tool_use_id,
        "name": "classify_incident_severity",
        "input": {"core_service_outage": outage, "evidence": "from the test", **facts},
    }}


class FakeBedrock:
    """Replays a scripted list of assistant turns and records what it was sent."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        content, stop_reason = self.turns.pop(0)
        return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": stop_reason}


@pytest.fixture
def dispatched(monkeypatch):
    sent = []

    def fake_workflow(workflow_type, severity, summary):
        sent.append({"workflow_type": workflow_type, "severity": severity, "summary": summary})
        return {"status": "dispatched_async", "workflow_type": workflow_type, "http_status": 202}

    monkeypatch.setattr(agent_loop, "execute_background_workflow", fake_workflow)
    monkeypatch.setattr(agent_loop, "retrieve_documents", lambda q: [])
    return sent


def _run(monkeypatch, turns):
    fake = FakeBedrock(turns)
    monkeypatch.setattr(agent_loop, "bedrock", fake)
    return agent_loop.run_agentic_rag("Log a P1 incident audit"), fake


def test_two_workflow_calls_in_one_turn_dispatch_once(monkeypatch, dispatched):
    result, fake = _run(monkeypatch, [
        ([_classify_call(), _workflow_call("a", "first wording"), _workflow_call("b", "second wording")],
         "tool_use"),
        ([{"text": "Audit logged."}], "end_turn"),
    ])
    assert [d["summary"] for d in dispatched] == ["first wording"]
    statuses = [t["result"]["status"] for t in result["trace"][1:]]
    assert statuses == ["dispatched_async", "skipped_duplicate"]
    # Every toolUse still gets a toolResult, or Bedrock rejects the next request.
    tool_results = fake.calls[1]["messages"][2]["content"]
    assert [r["toolResult"]["toolUseId"] for r in tool_results] == ["c", "a", "b"]
    assert result["answer"] == "Audit logged."


def test_workflow_calls_across_turns_dispatch_once(monkeypatch, dispatched):
    result, _ = _run(monkeypatch, [
        ([_classify_call(), _workflow_call("a", "one")], "tool_use"),
        ([_workflow_call("b", "two")], "tool_use"),
        ([{"text": "Done."}], "end_turn"),
    ])
    assert len(dispatched) == 1
    assert result["trace"][2]["result"]["status"] == "skipped_duplicate"


def test_each_request_gets_its_own_workflow(monkeypatch, dispatched):
    for _ in range(2):
        _run(monkeypatch, [
            ([_classify_call(), _workflow_call("a", "s")], "tool_use"),
            ([{"text": "Done."}], "end_turn"),
        ])
    assert len(dispatched) == 2


def test_prompt_asks_for_exactly_one_trigger():
    assert "exactly once" in agent_loop.SYSTEM_PROMPT


# ------------------------------------------------------------- severity rules
@pytest.mark.parametrize("facts, expected", [
    # The Redis case that came out P1 once and P2 once: slow, but nothing is down.
    ({"core_service_outage": False, "duration_minutes": 20}, "P2"),
    # HTTP 503s on checkout: a core outage.
    ({"core_service_outage": True}, "P1"),
    # DB pool exhausted beyond the SLA thresholds, even without failing requests.
    ({"core_service_outage": False, "db_connection_usage_pct": 100, "duration_minutes": 12}, "P1"),
    # Under 10 minutes, or at exactly 85%, is not over the P1 thresholds.
    ({"core_service_outage": False, "db_connection_usage_pct": 95, "duration_minutes": 8}, "P2"),
    ({"core_service_outage": False, "db_connection_usage_pct": 85, "duration_minutes": 30}, "P2"),
    # Unknown duration cannot satisfy "for over 10 minutes".
    ({"core_service_outage": False, "db_connection_usage_pct": 99}, "P2"),
    # The model sends JSON, so strings must be read correctly ("false" is not truthy here).
    ({"core_service_outage": "false"}, "P2"),
    ({"core_service_outage": "false", "db_connection_usage_pct": "90", "duration_minutes": "15"}, "P1"),
])
def test_severity_follows_sla_rules(facts, expected):
    assert classify_severity(**facts)["severity"] == expected


def test_rule_severity_overrides_the_model(monkeypatch, dispatched):
    result, _ = _run(monkeypatch, [
        ([_classify_call(outage=False), _workflow_call("a", "redis slow", severity="P1")], "tool_use"),
        ([{"text": "Logged as P2."}], "end_turn"),
    ])
    assert dispatched[0]["severity"] == "P2"
    wf = result["trace"][1]
    assert wf["input"]["severity"] == "P2"
    assert wf["input"]["severity_requested"] == "P1"
    assert result["trace"][0]["result"]["severity"] == "P2"


def test_workflow_before_classification_is_rejected(monkeypatch, dispatched):
    result, _ = _run(monkeypatch, [
        ([_workflow_call("a", "too early")], "tool_use"),
        ([_classify_call(), _workflow_call("b", "after classifying")], "tool_use"),
        ([{"text": "Done."}], "end_turn"),
    ])
    assert result["trace"][0]["result"]["status"] == "rejected"
    assert [d["summary"] for d in dispatched] == ["after classifying"]


def test_model_runs_at_temperature_zero(monkeypatch, dispatched):
    _, fake = _run(monkeypatch, [([{"text": "Hi."}], "end_turn")])
    assert fake.calls[0]["inferenceConfig"]["temperature"] == 0
