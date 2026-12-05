"""Tests for the demo console's AWS layer, run against moto (no real AWS calls).

    pip install -r webapp/requirements-dev.txt
    python -m pytest tests
"""

import json
import os
import sys
import time
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "webapp"))
from backend import Backend, Settings, extract_sources, extract_workflows, parse_log_event  # noqa: E402

BUCKET = "test-kb"
REGION = "ap-south-1"


@pytest.fixture
def backend():
    os.environ.update(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_DEFAULT_REGION=REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield Backend(Settings(bucket=BUCKET, region=REGION))


def test_upload_lists_and_rejects_bad_files(backend):
    key = backend.upload_document("../../My Policy (v2).md", b"# Leave policy\nTwo weeks.")
    assert key == "raw-docs/My_Policy_v2_.md"
    assert [d["key"] for d in backend.list_documents()] == [key]
    assert backend.read_document(key).startswith("# Leave policy")
    with pytest.raises(ValueError):
        backend.upload_document("policy.pdf", b"%PDF")
    with pytest.raises(ValueError):
        backend.upload_document("policy.md", b"\xff\xfe\x00")


def test_index_stats_counts_chunks_per_source(backend):
    assert backend.index_stats()["total"] == 0
    records = [{"source": "raw-docs/a.md"}, {"source": "raw-docs/a.md"}, {"source": "raw-docs/b.md"}]
    backend.s3.put_object(Bucket=BUCKET, Key="index/vectors.json", Body=json.dumps(records))
    stats = backend.index_stats()
    assert stats["total"] == 3
    assert stats["chunks"] == {"raw-docs/a.md": 2, "raw-docs/b.md": 1}


def test_audits_newest_first(backend):
    for ts, sev in [("20261201T100000Z", "P2"), ("20261203T100000Z", "P1")]:
        rec = {"record_id": ts, "timestamp_utc": ts, "severity": sev, "workflow_type": "create_incident_audit"}
        backend.s3.put_object(Bucket=BUCKET, Key=f"workflow-audits/create_incident_audit/{ts}.json",
                              Body=json.dumps(rec))
    audits = backend.list_audits()
    assert [a["severity"] for a in audits] == ["P1", "P2"]


def test_fetch_logs_parses_structured_and_report_lines(backend):
    logs = boto3.client("logs", region_name=REGION)
    group = "/aws/lambda/AgentOrchestratorLambda"
    logs.create_log_group(logGroupName=group)
    logs.create_log_stream(logGroupName=group, logStreamName="s")
    now = int(time.time() * 1000)
    logs.put_log_events(logGroupName=group, logStreamName="s", logEvents=[
        {"timestamp": now - 2000, "message": json.dumps({"event": "request_completed", "steps_taken": 3})},
        {"timestamp": now - 1000, "message": "REPORT RequestId: x\tDuration: 812.5 ms\tBilled Duration: 813 ms\t"
                                             "Memory Size: 128 MB\tMax Memory Used: 90 MB\tInit Duration: 401.2 ms"},
    ])
    rows = backend.fetch_logs("Agent orchestrator", minutes=5)
    assert rows[0]["event"] == "invocation_report"
    assert "cold_start_init=401.2 ms" in rows[0]["details"]
    assert rows[1]["event"] == "request_completed" and rows[1]["kind"] == "app"
    assert backend.fetch_logs("Ingestion worker") == []  # missing log group is not an error


def test_parse_error_line():
    row = parse_log_event({"timestamp": 0, "message": json.dumps({"event": "request_error", "error": "boom"})})
    assert row["kind"] == "error"


def test_extract_sources_and_workflows():
    result = {
        "answer": "See sla_policy.md",
        "trace": [
            {"tool": "retrieve_documents", "sources": [
                {"source": "raw-docs/a.md", "chunk_index": 0, "score": 0.5},
                {"source": "raw-docs/a.md", "chunk_index": 1, "score": 0.8},
                {"source": "raw-docs/b.md", "chunk_index": 0, "score": 0.6}]},
            {"tool": "execute_background_workflow", "input": {"severity": "P1", "workflow_type": "w"},
             "result": {"status": "dispatched_async"}},
        ],
    }
    assert [s["source"] for s in extract_sources(result)] == ["raw-docs/a.md", "raw-docs/b.md"]
    assert extract_sources(result)[0]["score"] == 0.8
    assert extract_workflows(result) == [{"severity": "P1", "workflow_type": "w", "status": "dispatched_async"}]
    # Older deployed API without per-step sources: fall back to names cited in the answer.
    assert extract_sources({"answer": "Per sla_policy.md", "trace": []})[0]["source"] == "raw-docs/sla_policy.md"


def test_local_mode_runs_agent_and_sees_new_documents(backend, monkeypatch):
    """Local mode runs the real agent loop; a stubbed Bedrock lets us check the trace and the index refresh."""
    backend.s3.put_object(Bucket=BUCKET, Key="index/vectors.json", Body=json.dumps(
        [{"source": "raw-docs/a.md", "chunk_index": 0, "text": "old", "embedding": [1.0, 0.0]}]))

    class FakeBody:
        def read(self):
            return json.dumps({"embedding": [1.0, 0.0]}).encode()

    class FakeBedrock:
        calls = 0

        def invoke_model(self, **_):
            return {"body": FakeBody()}

        def converse(self, **_):
            FakeBedrock.calls += 1
            if FakeBedrock.calls % 2:
                return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [
                    {"toolUse": {"toolUseId": "t1", "name": "retrieve_documents",
                                 "input": {"search_query": "policy"}}}]}}}
            return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [
                {"text": "<thinking>x</thinking>Answer from a.md"}]}}}

    backend.settings.functions["Background workflow"] = "BackgroundWorkflowLambda"
    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambdas" / "agent_orchestrator"))
    os.environ["BUCKET_NAME"] = BUCKET
    tools = importlib.import_module("tools")
    agent_loop = importlib.import_module("agent_loop")
    monkeypatch.setattr(tools, "s3", backend.s3)
    monkeypatch.setattr(tools, "bedrock", FakeBedrock())
    monkeypatch.setattr(agent_loop, "bedrock", FakeBedrock())
    monkeypatch.setattr(tools, "_VECTOR_CACHE", None)

    result = backend.ask("what is the policy?", "local")
    assert result["answer"] == "Answer from a.md"
    assert result["trace"][0]["sources"][0]["source"] == "raw-docs/a.md"

    # A document indexed after the cache warmed up must be visible on the next query.
    backend.s3.put_object(Bucket=BUCKET, Key="index/vectors.json", Body=json.dumps(
        [{"source": "raw-docs/new.md", "chunk_index": 0, "text": "new", "embedding": [1.0, 0.0]}]))
    result = backend.ask("what is the policy?", "local")
    assert result["trace"][0]["sources"][0]["source"] == "raw-docs/new.md"


def test_extract_severity_prefers_the_sla_rule():
    from backend import extract_severity

    result = {"trace": [
        {"tool": "classify_incident_severity", "result": {"severity": "P2", "rule": "SLA P2: degraded"}},
        {"tool": "execute_background_workflow", "input": {"severity": "P2"}, "result": {"status": "dispatched_async"}},
    ]}
    assert extract_severity(result) == {"severity": "P2", "rule": "SLA P2: degraded"}
    # Older Lambda versions only report severity on the workflow call.
    assert extract_severity({"trace": [{"tool": "execute_background_workflow", "input": {"severity": "P1"}}]})[
        "severity"] == "P1"
    assert extract_severity({"trace": []}) is None


def test_skipped_workflows_are_not_listed():
    result = {"trace": [
        {"tool": "execute_background_workflow", "input": {"summary": "a"}, "result": {"status": "dispatched_async"}},
        {"tool": "execute_background_workflow", "input": {"summary": "b"}, "result": {"status": "skipped_duplicate"}},
    ]}
    assert [w["summary"] for w in extract_workflows(result)] == ["a"]


def test_display_timezone_defaults_to_india():
    from datetime import datetime, timezone

    from backend import display_timezone

    tz = display_timezone(None)
    utc = datetime(2026, 12, 5, 3, 36, 7, tzinfo=timezone.utc)
    assert utc.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z") == "2026-12-05 09:06:07 IST"
    assert display_timezone("Not/AZone") is timezone.utc
