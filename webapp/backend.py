"""AWS access layer for the demo console.

Everything that touches AWS lives here, so the Streamlit UI stays thin and
this module can be tested on its own. It uses the standard boto3 credential
chain (``aws configure``, AWS_PROFILE, SSO, ...) on the machine that runs the
app, so no keys ever reach the browser.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import boto3

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_PREFIX = "raw-docs/"
AUDIT_PREFIX = "workflow-audits/"
ALLOWED_DOC_EXTENSIONS = (".md", ".txt")
MAX_DOC_BYTES = 2 * 1024 * 1024
DEFAULT_DISPLAY_TIMEZONE = "Asia/Kolkata"

DEFAULT_FUNCTIONS = {
    "Agent orchestrator": "AgentOrchestratorLambda",
    "Ingestion worker": "IngestionWorkerLambda",
    "Background workflow": "BackgroundWorkflowLambda",
}


@dataclass
class Settings:
    bucket: str
    region: str = "ap-south-1"
    api_url: str = ""
    index_key: str = "index/vectors.json"
    functions: dict = field(default_factory=lambda: dict(DEFAULT_FUNCTIONS))

    @classmethod
    def from_env(cls) -> "Settings":
        functions = dict(DEFAULT_FUNCTIONS)
        functions["Agent orchestrator"] = os.environ.get("ORCHESTRATOR_FUNCTION_NAME", functions["Agent orchestrator"])
        functions["Ingestion worker"] = os.environ.get("INGESTION_FUNCTION_NAME", functions["Ingestion worker"])
        functions["Background workflow"] = os.environ.get(
            "BACKGROUND_WORKER_FUNCTION_NAME", functions["Background workflow"]
        )
        return cls(
            bucket=os.environ.get("BUCKET_NAME", ""),
            region=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "ap-south-1",
            api_url=os.environ.get("API_URL", "").strip(),
            index_key=os.environ.get("INDEX_KEY", "index/vectors.json"),
            functions=functions,
        )


class Backend:
    def __init__(self, settings: Settings):
        self.settings = settings
        os.environ.setdefault("AWS_DEFAULT_REGION", settings.region)
        self.s3 = boto3.client("s3", region_name=settings.region)
        self.logs = boto3.client("logs", region_name=settings.region)
        self.sts = boto3.client("sts", region_name=settings.region)

    # ------------------------------------------------------------------ health
    def whoami(self) -> dict:
        ident = self.sts.get_caller_identity()
        return {"account": ident["Account"], "arn": ident["Arn"]}

    # ------------------------------------------------------------------ query
    def ask(self, query: str, mode: str) -> dict:
        """Run the agent. mode is 'api' (deployed API Gateway) or 'local' (in-process)."""
        start = time.time()
        if mode == "api":
            result = self._ask_api(query)
        else:
            result = self._ask_local(query)
        result.setdefault("total_latency_ms", round((time.time() - start) * 1000))
        result["mode"] = mode
        return result

    def _ask_api(self, query: str) -> dict:
        if not self.settings.api_url:
            raise RuntimeError("API_URL is not set. Set it, or switch to local mode.")
        req = urllib.request.Request(
            self.settings.api_url,
            data=json.dumps({"query": query}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"API returned HTTP {exc.code}: {detail}") from exc

    def _ask_local(self, query: str) -> dict:
        os.environ["BUCKET_NAME"] = self.settings.bucket
        os.environ["INDEX_KEY"] = self.settings.index_key
        os.environ["BACKGROUND_WORKER_FUNCTION_NAME"] = self.settings.functions["Background workflow"]
        agent_dir = str(ROOT_DIR / "lambdas" / "agent_orchestrator")
        if agent_dir not in sys.path:
            sys.path.insert(0, agent_dir)
        import agent_loop  # noqa: E402
        import tools  # noqa: E402

        tools.BUCKET_NAME = self.settings.bucket
        tools.INDEX_KEY = self.settings.index_key
        return agent_loop.run_agentic_rag(query)

    # ------------------------------------------------------------- knowledge
    def list_documents(self) -> list[dict]:
        docs = []
        for obj in self._list_objects(DOCS_PREFIX):
            if obj["Key"].endswith("/"):
                continue
            docs.append({
                "key": obj["Key"],
                "name": obj["Key"][len(DOCS_PREFIX):],
                "size_kb": round(obj["Size"] / 1024, 1),
                "uploaded": obj["LastModified"],
            })
        docs.sort(key=lambda d: d["uploaded"], reverse=True)
        return docs

    def read_document(self, key: str) -> str:
        body = self.s3.get_object(Bucket=self.settings.bucket, Key=key)["Body"].read()
        return body.decode("utf-8", errors="replace")

    def index_stats(self) -> dict:
        """Chunks per source in the vector index, plus when it was last written."""
        try:
            obj = self.s3.get_object(Bucket=self.settings.bucket, Key=self.settings.index_key)
        except self.s3.exceptions.NoSuchKey:
            return {"chunks": {}, "total": 0, "updated": None}
        records = json.loads(obj["Body"].read().decode("utf-8"))
        chunks: dict[str, int] = {}
        for rec in records:
            chunks[rec.get("source", "?")] = chunks.get(rec.get("source", "?"), 0) + 1
        return {"chunks": chunks, "total": len(records), "updated": obj.get("LastModified")}

    @staticmethod
    def safe_doc_name(filename: str) -> str:
        name = Path(filename).name.strip()
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        if not name or not name.lower().endswith(ALLOWED_DOC_EXTENSIONS):
            raise ValueError("Only .md and .txt documents can be indexed.")
        return name

    def upload_document(self, filename: str, data: bytes) -> str:
        if len(data) > MAX_DOC_BYTES:
            raise ValueError("File is larger than 2 MB.")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("File must be UTF-8 text.") from exc
        key = DOCS_PREFIX + self.safe_doc_name(filename)
        content_type = "text/markdown" if key.endswith(".md") else "text/plain"
        self.s3.put_object(Bucket=self.settings.bucket, Key=key, Body=data, ContentType=content_type)
        return key

    def index_locally(self, key: str) -> dict:
        """Run the ingestion handler from this machine (fallback if the S3 trigger is not wired)."""
        os.environ["BUCKET_NAME"] = self.settings.bucket
        os.environ["INDEX_KEY"] = self.settings.index_key
        spec = importlib.util.spec_from_file_location(
            "ingestion_handler_mod", ROOT_DIR / "lambdas" / "ingestion_worker" / "handler.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        event = {"Records": [{"s3": {"bucket": {"name": self.settings.bucket}, "object": {"key": key}}}]}
        result = mod.lambda_handler(event, None)
        return json.loads(result["body"])

    # ----------------------------------------------------------------- audits
    def list_audits(self, limit: int = 200) -> list[dict]:
        objs = [o for o in self._list_objects(AUDIT_PREFIX) if o["Key"].endswith(".json")]
        objs.sort(key=lambda o: o["LastModified"], reverse=True)
        audits = []
        for obj in objs[:limit]:
            try:
                rec = json.loads(
                    self.s3.get_object(Bucket=self.settings.bucket, Key=obj["Key"])["Body"].read().decode("utf-8")
                )
            except Exception as exc:  # a broken record should not hide the rest
                rec = {"summary": f"(could not read: {exc})"}
            rec["_key"] = obj["Key"]
            rec["_time"] = _audit_time(rec, obj["LastModified"])
            audits.append(rec)
        audits.sort(key=lambda a: a["_time"], reverse=True)
        return audits

    # ------------------------------------------------------------------- logs
    def fetch_logs(self, function_label: str, minutes: int = 60, limit: int = 300) -> list[dict]:
        fn = self.settings.functions[function_label]
        start = int((datetime.now(timezone.utc) - timedelta(minutes=minutes)).timestamp() * 1000)
        events, token = [], None
        while len(events) < limit:
            kwargs = {"logGroupName": f"/aws/lambda/{fn}", "startTime": start, "limit": min(100, limit)}
            if token:
                kwargs["nextToken"] = token
            try:
                page = self.logs.filter_log_events(**kwargs)
            except self.logs.exceptions.ResourceNotFoundException:
                return []
            events.extend(page.get("events", []))
            token = page.get("nextToken")
            if not token:
                break
        events.sort(key=lambda e: e["timestamp"], reverse=True)
        return [parse_log_event(e) for e in events[:limit]]

    # ---------------------------------------------------------------- helpers
    def _list_objects(self, prefix: str) -> list[dict]:
        out = []
        paginator = self.s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.settings.bucket, Prefix=prefix):
            out.extend(page.get("Contents", []))
        return out


_REPORT_RE = re.compile(
    r"Duration: (?P<duration>[\d.]+) ms.*?Max Memory Used: (?P<memory>\d+) MB(?:.*?Init Duration: (?P<init>[\d.]+) ms)?",
    re.DOTALL,
)


def parse_log_event(event: dict) -> dict:
    """Turn a CloudWatch event into a row: structured JSON lines and REPORT lines are expanded."""
    msg = event.get("message", "").strip()
    row = {
        "time": datetime.fromtimestamp(event["timestamp"] / 1000, tz=timezone.utc),
        "kind": "log",
        "event": "",
        "details": msg,
    }
    if msg.startswith("{"):
        try:
            data = json.loads(msg)
            row["kind"] = "app"
            row["event"] = data.pop("event", "")
            row["details"] = ", ".join(f"{k}={_short(v)}" for k, v in data.items())
            row["data"] = data
            if "error" in row["event"]:
                row["kind"] = "error"
            return row
        except json.JSONDecodeError:
            pass
    if msg.startswith("REPORT"):
        m = _REPORT_RE.search(msg)
        row["kind"] = "platform"
        row["event"] = "invocation_report"
        if m:
            parts = [f"duration={m['duration']} ms", f"max_memory={m['memory']} MB"]
            if m["init"]:
                parts.append(f"cold_start_init={m['init']} ms")
            row["details"] = ", ".join(parts)
    elif msg.startswith(("START", "END", "INIT_START")):
        row["kind"] = "platform"
        row["event"] = msg.split(" ", 1)[0].lower()
    elif "Traceback" in msg or "[ERROR]" in msg or "Task timed out" in msg:
        row["kind"] = "error"
        row["event"] = "error"
    return row


def _audit_time(record: dict, fallback: datetime) -> datetime:
    try:
        return datetime.strptime(record["timestamp_utc"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return fallback


def _short(value, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def extract_sources(result: dict) -> list[dict]:
    """Best retrieval score per source document, from the trace (or the answer text as a fallback)."""
    best: dict[str, float] = {}
    for step in result.get("trace", []):
        for hit in step.get("sources", []):
            best[hit["source"]] = max(best.get(hit["source"], 0.0), hit.get("score", 0.0))
    if not best:
        for name in re.findall(r"[\w./-]+\.(?:md|txt)", result.get("answer", "")):
            best.setdefault(name if name.startswith(DOCS_PREFIX) else DOCS_PREFIX + Path(name).name, None)
    return [{"source": k, "score": v} for k, v in sorted(best.items(), key=lambda kv: -(kv[1] or 0))]


def extract_severity(result: dict) -> dict | None:
    """The severity the agent assigned: from the SLA rule check, else from a triggered workflow."""
    for step in reversed(result.get("trace", [])):
        if step.get("tool") == "classify_incident_severity" and (step.get("result") or {}).get("severity"):
            return {"severity": step["result"]["severity"], "rule": step["result"].get("rule", "")}
    for step in reversed(result.get("trace", [])):
        if step.get("tool") == "execute_background_workflow" and step.get("input", {}).get("severity"):
            return {"severity": step["input"]["severity"], "rule": ""}
    return None


def display_timezone(name: str | None) -> tzinfo:
    """Time zone for showing times in the console. Defaults to India (IST); falls back to UTC if unknown."""
    try:
        return ZoneInfo(name or DEFAULT_DISPLAY_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def extract_workflows(result: dict) -> list[dict]:
    return [
        {**step.get("input", {}), "status": (step.get("result") or {}).get("status", "dispatched")}
        for step in result.get("trace", [])
        if step.get("tool") == "execute_background_workflow"
        and (step.get("result") or {}).get("status") not in ("skipped_duplicate", "rejected")
    ]
