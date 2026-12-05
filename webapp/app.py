"""Agentic RAG demo console.

Run from the repository root:
    streamlit run webapp/app.py

Locally, AWS access uses the credentials already configured on this machine
(``aws configure`` / AWS_PROFILE). On Streamlit Community Cloud it uses the
app's secrets (see docs/DEPLOY_STREAMLIT_CLOUD.md). Either way, nothing
secret is sent to the browser.
"""

from __future__ import annotations

import hmac
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backend import (  # noqa: E402
    DEFAULT_FUNCTIONS,
    DOCS_PREFIX,
    Backend,
    Settings,
    display_timezone,
    extract_severity,
    extract_sources,
    extract_workflows,
)

DEFAULT_BUCKET = "kamalesh-agentic-rag-kb-992382391792-mumbai"
SAMPLE_QUERIES = {
    "DB connection exhaustion (P1)": (
        "We are seeing HTTP 503 errors and 'remaining connection slots are reserved' in CloudWatch "
        "for over 12 minutes. Check our runbook and SLA policy, and trigger the appropriate background workflow."
    ),
    "Redis cache misses": (
        "Our Redis cache hit rate dropped below 60% and p95 latency doubled. What does the cache runbook "
        "say to check first, and what severity is this under our SLA policy?"
    ),
    "Escalation policy": "Who must be notified for a P1 incident and within how many minutes?",
}
SEVERITY_COLORS = {"P1": "#d92d20", "P2": "#dc6803", "P3": "#1570ef", "P4": "#667085"}

st.set_page_config(page_title="Agentic RAG Console", page_icon="🛰️", layout="wide")

st.markdown(
    """
    <style>
      .block-container {padding-top: 2rem; max-width: 1250px;}
      .hero {padding: 1.1rem 1.4rem; border-radius: 14px; color: #fff;
             background: linear-gradient(120deg, #101828 0%, #1d2939 55%, #0b4a6f 100%); margin-bottom: 1rem;}
      .hero h1 {font-size: 1.55rem; margin: 0 0 .25rem 0; color: #fff;}
      .hero p {margin: 0; color: #d0d5dd; font-size: .92rem;}
      .chip {display: inline-block; padding: .15rem .55rem; margin: .45rem .3rem 0 0; border-radius: 999px;
             font-size: .75rem; background: rgba(255,255,255,.12); color: #e4e7ec;}
      .sev {display: inline-block; padding: .2rem .7rem; border-radius: 6px; color: #fff; font-weight: 700;}
      .src {display: flex; justify-content: space-between; padding: .35rem .6rem; border-radius: 8px;
            border: 1px solid rgba(128,128,128,.25); margin-bottom: .35rem; font-size: .88rem;}
      .step {padding: .55rem .8rem; border-radius: 10px; border: 1px solid rgba(128,128,128,.25);
             margin-bottom: .45rem; font-size: .88rem;}
      .muted {color: #667085; font-size: .82rem;}
    </style>
    """,
    unsafe_allow_html=True,
)


# ----------------------------------------------------------- secrets & access
SECRET_KEYS = (
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION", "BUCKET_NAME", "API_URL",
    "DEMO_PASSWORD", "MAX_QUERIES_PER_SESSION", "ALLOW_UPLOADS", "DISPLAY_TIMEZONE",
)


def load_secrets_into_env() -> None:
    """Copy Streamlit secrets (hosted deployments) into the environment so boto3 and Settings see them."""
    try:
        for key in SECRET_KEYS:
            if key in st.secrets and not os.environ.get(key):
                os.environ[key] = str(st.secrets[key])
    except Exception:  # noqa: BLE001 - no secrets.toml when running locally
        pass


load_secrets_into_env()
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "")
HOSTED = bool(DEMO_PASSWORD)  # a password means the app is shared, so settings are locked
MAX_QUERIES = int(os.environ.get("MAX_QUERIES_PER_SESSION", "0") or 0)
ALLOW_UPLOADS = os.environ.get("ALLOW_UPLOADS", "true").lower() not in ("0", "false", "no")
DISPLAY_TZ = display_timezone(os.environ.get("DISPLAY_TIMEZONE"))
TZ_LABEL = datetime.now(DISPLAY_TZ).strftime("%Z") or "UTC"  # e.g. "IST"


def local_time(dt: datetime, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """Format a UTC timestamp in the console's display time zone (India by default)."""
    return dt.astimezone(DISPLAY_TZ).strftime(fmt)


def password_gate() -> None:
    if not DEMO_PASSWORD or st.session_state.get("authenticated"):
        return
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        st.markdown("### 🛰️ Agentic RAG Operations Console")
        st.caption("This demo is password protected.")
        with st.form("login"):
            pw = st.text_input("Password", type="password")
            if st.form_submit_button("Enter", type="primary"):
                if hmac.compare_digest(pw.encode(), DEMO_PASSWORD.encode()):
                    st.session_state["authenticated"] = True
                    st.rerun()
                st.error("Wrong password.")
    st.stop()


password_gate()

# --------------------------------------------------------------------- sidebar
env = Settings.from_env()
with st.sidebar:
    st.header("Connection")
    if HOSTED:
        bucket, region, api_url = env.bucket or DEFAULT_BUCKET, env.region, env.api_url
        st.markdown(f"**Bucket** `{bucket}`  \n**Region** `{region}`")
        mode = "api" if api_url else "local"
        st.markdown(f"**Queries run through** {'API Gateway' if api_url else 'the agent inside this app'}")
    else:
        bucket = st.text_input("S3 bucket", env.bucket or DEFAULT_BUCKET)
        region = st.text_input("AWS region", env.region)
        api_url = st.text_input("API Gateway URL (optional)", env.api_url, placeholder="https://xxxx.execute-api...")
        mode_label = st.radio(
            "Run queries through",
            ["Deployed API Gateway", "This computer (local agent)"],
            index=0 if api_url else 1,
            help="Deployed API calls your live Lambda. Local runs the same agent code here with your AWS credentials.",
        )
        mode = "api" if mode_label.startswith("Deployed") else "local"


@st.cache_resource(show_spinner=False)
def get_backend(bucket: str, region: str, api_url: str) -> Backend:
    s = Settings(bucket=bucket, region=region, api_url=api_url.strip(), index_key=env.index_key, functions=env.functions)
    return Backend(s)


backend = get_backend(bucket, region, api_url)


@st.cache_data(ttl=300, show_spinner=False)
def cached_identity(bucket: str, region: str) -> dict:
    return backend.whoami()


with st.sidebar:
    try:
        ident = cached_identity(bucket, region)
        st.success(f"AWS connected · account …{ident['account'][-4:]}")
    except Exception as exc:  # noqa: BLE001
        st.error(f"AWS credentials not found or invalid.\n\n{exc}")
        st.caption("Hosted: check the app's secrets. Local: run `aws configure` (or set AWS_PROFILE) first.")
    if mode == "api" and not api_url:
        st.warning("Set the API Gateway URL, or switch to local mode.")
    st.divider()
    st.caption("AWS credentials stay on the server running this app. The browser never sees them.")
    if HOSTED and st.button("Log out"):
        st.session_state.clear()
        st.rerun()

st.markdown(
    """
    <div class="hero">
      <h1>🛰️ Autonomous Agentic RAG · Operations Console</h1>
      <p>Ask the agent, manage the policy knowledge base, and review audit trails without opening the AWS console.</p>
      <span class="chip">Bedrock Converse tool loop</span><span class="chip">Titan V2 embeddings</span>
      <span class="chip">S3 vector index</span><span class="chip">Async Lambda workflows</span>
      <span class="chip">ap-south-1</span>
    </div>
    """,
    unsafe_allow_html=True,
)

tab_ask, tab_kb, tab_audit = st.tabs(["💬  Ask the agent", "📚  Knowledge base", "🧾  Audit trail & logs"])


def severity_badge(sev: str) -> str:
    color = SEVERITY_COLORS.get((sev or "").upper()[:2], "#475467")
    return f'<span class="sev" style="background:{color}">{sev}</span>'


# ------------------------------------------------------------------ ask agent
with tab_ask:
    st.caption("Try a sample scenario:")
    cols = st.columns(len(SAMPLE_QUERIES))
    for col, (label, text) in zip(cols, SAMPLE_QUERIES.items()):
        if col.button(label, width="stretch"):
            st.session_state["query"] = text

    query = st.text_area(
        "Incident or question",
        key="query",
        height=110,
        placeholder="Describe an incident, or ask about a policy...",
    )
    limit_hit = bool(MAX_QUERIES) and st.session_state.get("query_count", 0) >= MAX_QUERIES
    run = st.button("Run agent", type="primary", disabled=not query.strip() or limit_hit)

    if run:
        st.session_state["query_count"] = st.session_state.get("query_count", 0) + 1
        with st.status("Agent is planning, retrieving and acting…", expanded=False) as status:
            try:
                result = backend.ask(query.strip(), mode)
                st.session_state["last_result"] = result
                st.session_state.pop("last_error", None)
                status.update(label=f"Done in {result.get('steps_taken', '?')} steps", state="complete")
            except Exception as exc:  # noqa: BLE001
                st.session_state["last_error"] = str(exc)
                st.session_state.pop("last_result", None)
                status.update(label="Agent call failed", state="error")

    if MAX_QUERIES and st.session_state.get("query_count", 0) >= MAX_QUERIES:
        st.info("This demo session has used all its queries. Open the link in a new tab to start again.")

    if err := st.session_state.get("last_error"):
        st.error(err)

    if result := st.session_state.get("last_result"):
        workflows = extract_workflows(result)
        sources = extract_sources(result)
        assigned = extract_severity(result)
        severity = assigned["severity"] if assigned else None

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total latency", f"{result.get('total_latency_ms', 0) / 1000:.1f} s")
        m2.metric("Reasoning steps", result.get("steps_taken", "–"))
        m3.metric("Tool calls", len(result.get("trace", [])))
        m4.metric("Run via", "API Gateway" if result.get("mode") == "api" else "Local agent")

        left, right = st.columns([3, 2], gap="large")
        with left:
            st.subheader("Answer")
            with st.container(border=True):
                st.markdown(result.get("answer", ""))
        with right:
            st.subheader("Severity")
            if severity:
                st.markdown(severity_badge(severity), unsafe_allow_html=True)
                if assigned.get("rule"):
                    st.caption(f"Rule applied: {assigned['rule']}")
            else:
                st.markdown('<span class="muted">No incident was classified, so no severity was assigned.</span>',
                            unsafe_allow_html=True)
            if workflows:
                for wf in workflows:
                    st.markdown(
                        f"**Workflow:** `{wf.get('workflow_type')}` · {wf.get('status')}  \n"
                        f'<span class="muted">{wf.get("summary", "")}</span>',
                        unsafe_allow_html=True,
                    )
                st.caption("The audit record appears in the Audit trail tab within a few seconds.")

            st.subheader("Sources")
            if sources:
                for s in sources:
                    score = f"{s['score']:.3f}" if s["score"] is not None else "cited"
                    st.markdown(
                        f'<div class="src"><span>📄 {s["source"].removeprefix(DOCS_PREFIX)}</span>'
                        f'<span class="muted">{score}</span></div>',
                        unsafe_allow_html=True,
                    )
            else:
                st.markdown('<span class="muted">No documents retrieved.</span>', unsafe_allow_html=True)

        st.subheader("Tool trace")
        for step in result.get("trace", []):
            icon = {"retrieve_documents": "🔎", "classify_incident_severity": "⚖️"}.get(step["tool"], "⚙️")
            inp = step.get("input", {})
            res = step.get("result") or {}
            if step["tool"] == "classify_incident_severity":
                detail = f"{res.get('severity')} · {res.get('rule', '')}"
            else:
                detail = inp.get("search_query") or f"{inp.get('workflow_type')} · {inp.get('severity')}"
                if res.get("status") in ("skipped_duplicate", "rejected"):
                    detail += f" · {res['status']}"
            hits = ", ".join(
                f"{h['source'].removeprefix(DOCS_PREFIX)}#{h['chunk_index']} ({h['score']:.2f})"
                for h in step.get("sources", [])
            )
            st.markdown(
                f'<div class="step"><b>Step {step["step"]}</b> · {icon} <code>{step["tool"]}</code> '
                f'<span class="muted">· {step.get("latency_ms", "?")} ms</span><br>{detail}'
                + (f'<br><span class="muted">→ {hits}</span>' if hits else "")
                + "</div>",
                unsafe_allow_html=True,
            )
        with st.expander("Raw JSON response"):
            st.json(result)


# -------------------------------------------------------------- knowledge base
@st.cache_data(ttl=20, show_spinner=False)
def cached_docs(bucket: str) -> list[dict]:
    return backend.list_documents()


@st.cache_data(ttl=20, show_spinner=False)
def cached_index(bucket: str) -> dict:
    return backend.index_stats()


def wait_for_index(keys: list[str], before, timeout_s: int = 90) -> set[str]:
    """Poll the vector index until every uploaded key has chunks (S3 trigger -> IngestionWorkerLambda).

    ``before`` is the index's LastModified from before the upload, so a re-uploaded
    document only counts once the index has actually been rewritten.
    """
    deadline = time.time() + timeout_s
    pending = set(keys)
    bar = st.progress(0.0, text="Waiting for IngestionWorkerLambda to embed and index…")
    while pending and time.time() < deadline:
        stats = backend.index_stats()
        fresh = stats["updated"] is not None and (before is None or stats["updated"] > before)
        if fresh:
            pending = {k for k in pending if stats["chunks"].get(k, 0) == 0}
        bar.progress(min(1 - (deadline - time.time()) / timeout_s, 1.0),
                     text=f"Indexing {len(keys) - len(pending)}/{len(keys)} documents…")
        if pending:
            time.sleep(3)
    bar.empty()
    return pending


with tab_kb:
    up_col, list_col = st.columns([2, 3], gap="large")
    with up_col:
        st.subheader("Add policy documents")
        st.caption(
            "Upload `.md` or `.txt` files. They go to `raw-docs/` in S3, which triggers "
            "IngestionWorkerLambda to chunk, embed and add them to the vector index."
        )
        if not ALLOW_UPLOADS:
            st.info("Uploads are turned off for this demo.")
        files = st.file_uploader("Documents", type=["md", "txt"], accept_multiple_files=True,
                                 label_visibility="collapsed", disabled=not ALLOW_UPLOADS)
        if st.button("Upload and index", type="primary", disabled=not files or not ALLOW_UPLOADS):
            # One file at a time: IngestionWorkerLambda rewrites the whole index, so
            # parallel triggers could overwrite each other's chunks.
            not_indexed = []
            for f in files:
                try:
                    index_before = backend.index_stats()["updated"]
                    key = backend.upload_document(f.name, f.getvalue())
                except Exception as exc:  # noqa: BLE001
                    st.error(f"{f.name}: {exc}")
                    continue
                st.write(f"⬆️ Uploaded `{key}`")
                if wait_for_index([key], index_before):
                    not_indexed.append(key)
                else:
                    st.write(f"✅ `{key.removeprefix(DOCS_PREFIX)}` indexed")
            cached_docs.clear()
            cached_index.clear()
            if not_indexed:
                st.session_state["pending_index"] = not_indexed
            else:
                st.session_state.pop("pending_index", None)
                st.success("Done. The agent can use these documents now.")

        if pending := st.session_state.get("pending_index"):
            st.warning(
                "Not indexed yet: " + ", ".join(k.removeprefix(DOCS_PREFIX) for k in pending)
                + ". The S3 trigger may be slow or not configured."
            )
            if st.button("Index them from this computer"):
                with st.spinner("Embedding with Titan V2…"):
                    for key in pending:
                        res = backend.index_locally(key)
                        st.info(f"{key.removeprefix(DOCS_PREFIX)}: {res['chunks_indexed']} chunks indexed")
                st.session_state.pop("pending_index", None)
                cached_index.clear()

    with list_col:
        head, btn = st.columns([4, 1])
        head.subheader("Indexed knowledge")
        if btn.button("Refresh", key="refresh_kb"):
            cached_docs.clear()
            cached_index.clear()
        try:
            docs = cached_docs(bucket)
            stats = cached_index(bucket)
            k1, k2, k3 = st.columns(3)
            k1.metric("Documents", len(docs))
            k2.metric("Vector chunks", stats["total"])
            k3.metric("Index updated", local_time(stats["updated"], "%d %b, %H:%M") if stats["updated"] else "never")
            if docs:
                df = pd.DataFrame([
                    {
                        "Document": d["name"],
                        "Chunks": stats["chunks"].get(d["key"], 0),
                        "Status": "✅ indexed" if stats["chunks"].get(d["key"]) else "⏳ not indexed",
                        "Size (KB)": d["size_kb"],
                        f"Uploaded ({TZ_LABEL})": local_time(d["uploaded"], "%Y-%m-%d %H:%M"),
                    }
                    for d in docs
                ])
                st.dataframe(df, hide_index=True, width="stretch")
                pick = st.selectbox("Preview a document", [d["name"] for d in docs])
                if pick:
                    with st.expander(f"📄 {pick}", expanded=False):
                        st.markdown(backend.read_document(DOCS_PREFIX + pick))
            else:
                st.info("No documents in raw-docs/ yet.")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not read the bucket: {exc}")


# -------------------------------------------------------------------- audits
@st.cache_data(ttl=15, show_spinner=False)
def cached_audits(bucket: str) -> list[dict]:
    return backend.list_audits()


@st.cache_data(ttl=15, show_spinner=False)
def cached_logs(region: str, label: str, minutes: int) -> list[dict]:
    return backend.fetch_logs(label, minutes)


with tab_audit:
    sub_audit, sub_logs = st.tabs(["Workflow audit records", "Lambda logs (CloudWatch)"])

    with sub_audit:
        head, btn = st.columns([4, 1])
        head.caption("Records written by BackgroundWorkflowLambda to `workflow-audits/` in S3.")
        if btn.button("Refresh", key="refresh_audits"):
            cached_audits.clear()
        try:
            audits = cached_audits(bucket)
        except Exception as exc:  # noqa: BLE001
            audits = []
            st.error(f"Could not read audits: {exc}")
        if audits:
            sevs = sorted({a.get("severity", "?") for a in audits})
            types = sorted({a.get("workflow_type", "?") for a in audits})
            f1, f2 = st.columns(2)
            sev_f = f1.multiselect("Severity", sevs, default=sevs)
            type_f = f2.multiselect("Workflow", types, default=types)
            rows = [a for a in audits if a.get("severity", "?") in sev_f and a.get("workflow_type", "?") in type_f]
            c1, c2, c3 = st.columns(3)
            c1.metric("Audit records", len(rows))
            c2.metric("P1 incidents", sum(1 for a in rows if str(a.get("severity", "")).upper().startswith("P1")))
            c3.metric("Latest", local_time(rows[0]["_time"], f"%d %b, %H:%M {TZ_LABEL}") if rows else "–")
            df = pd.DataFrame([
                {
                    f"Time ({TZ_LABEL})": local_time(a["_time"]),
                    "Severity": a.get("severity"),
                    "Workflow": a.get("workflow_type"),
                    "Status": a.get("status"),
                    "Summary": a.get("summary"),
                    "Record": a.get("record_id"),
                }
                for a in rows
            ])
            st.dataframe(
                df, hide_index=True, width="stretch",
                column_config={"Summary": st.column_config.TextColumn(width="large")},
            )
            if rows:
                rec_id = st.selectbox("Inspect record", [a.get("record_id") or a["_key"] for a in rows])
                rec = next(a for a in rows if (a.get("record_id") or a["_key"]) == rec_id)
                st.markdown(severity_badge(rec.get("severity", "?")) + f"&nbsp; `s3://{bucket}/{rec['_key']}`",
                            unsafe_allow_html=True)
                st.json({k: v for k, v in rec.items() if not k.startswith("_")})
        else:
            st.info("No audit records yet. Run a query that asks the agent to trigger a workflow.")

    with sub_logs:
        l1, l2, l3, l4 = st.columns([2, 1, 1, 1])
        fn_label = l1.selectbox("Function", list(DEFAULT_FUNCTIONS))
        window = l2.selectbox("Window", [15, 60, 360, 1440], index=1, format_func=lambda m: f"last {m // 60 or m}{'h' if m >= 60 else ' min'}")
        show_platform = l3.toggle("START/END lines", value=False)
        if l4.button("Refresh", key="refresh_logs"):
            cached_logs.clear()
        try:
            rows = cached_logs(region, fn_label, window)
        except Exception as exc:  # noqa: BLE001
            rows = []
            st.error(f"Could not read CloudWatch logs: {exc}")
        if not show_platform:
            rows = [r for r in rows if r["kind"] != "platform" or r["event"] == "invocation_report"]
        if rows:
            errors = sum(1 for r in rows if r["kind"] == "error")
            reports = [r for r in rows if r["event"] == "invocation_report"]
            cold = sum(1 for r in reports if "cold_start" in r["details"])
            c1, c2, c3 = st.columns(3)
            c1.metric("Invocations", len(reports))
            c2.metric("Cold starts", cold)
            c3.metric("Errors", errors)
            df = pd.DataFrame([
                {
                    f"Time ({TZ_LABEL})": local_time(r["time"]),
                    "Type": {"app": "📊 app", "platform": "⚙️ lambda", "error": "🛑 error"}.get(r["kind"], r["kind"]),
                    "Event": r["event"],
                    "Details": r["details"],
                }
                for r in rows
            ])
            st.dataframe(df, hide_index=True, width="stretch",
                         column_config={"Details": st.column_config.TextColumn(width="large")})
        else:
            st.info(f"No log events for {env.functions[fn_label]} in this window.")
