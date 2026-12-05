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


def _workflow_call(tool_use_id, summary):
    return {"toolUse": {
        "toolUseId": tool_use_id,
        "name": "execute_background_workflow",
        "input": {"workflow_type": "create_incident_audit", "severity": "P1", "summary": summary},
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
        ([_workflow_call("a", "first wording"), _workflow_call("b", "second wording")], "tool_use"),
        ([{"text": "Audit logged."}], "end_turn"),
    ])
    assert [d["summary"] for d in dispatched] == ["first wording"]
    statuses = [t["result"]["status"] for t in result["trace"]]
    assert statuses == ["dispatched_async", "skipped_duplicate"]
    # Every toolUse still gets a toolResult, or Bedrock rejects the next request.
    tool_results = fake.calls[1]["messages"][2]["content"]
    assert [r["toolResult"]["toolUseId"] for r in tool_results] == ["a", "b"]
    assert result["answer"] == "Audit logged."


def test_workflow_calls_across_turns_dispatch_once(monkeypatch, dispatched):
    result, _ = _run(monkeypatch, [
        ([_workflow_call("a", "one")], "tool_use"),
        ([_workflow_call("b", "two")], "tool_use"),
        ([{"text": "Done."}], "end_turn"),
    ])
    assert len(dispatched) == 1
    assert result["trace"][1]["result"]["status"] == "skipped_duplicate"


def test_each_request_gets_its_own_workflow(monkeypatch, dispatched):
    for _ in range(2):
        _run(monkeypatch, [
            ([_workflow_call("a", "s")], "tool_use"),
            ([{"text": "Done."}], "end_turn"),
        ])
    assert len(dispatched) == 2


def test_prompt_asks_for_exactly_one_trigger():
    assert "exactly once" in agent_loop.SYSTEM_PROMPT
