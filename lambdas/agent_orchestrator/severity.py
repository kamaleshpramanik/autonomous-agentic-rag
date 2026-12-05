"""Deterministic incident severity, following sample_docs/sla_policy.md.

The model is good at reading an incident description and pulling out facts, but
asked to "judge" severity it can rate the same incident P1 once and P2 the next
time. So the model only extracts the facts, and these rules decide. The same
facts always give the same severity.

If you change the SLA policy document, change the thresholds here too.
"""

# P1 trigger: database connection exhaustion exceeding 85% capacity for over 10 minutes.
DB_EXHAUSTION_PCT = 85
DB_EXHAUSTION_MINUTES = 10


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _as_number(value) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def classify_severity(
    core_service_outage,
    db_connection_usage_pct=None,
    duration_minutes=None,
) -> dict:
    """Return {"severity", "rule"} for the given incident facts.

    Inputs come from the model as JSON, so strings such as "false" or "90" are accepted too.
    """
    core_service_outage = _as_bool(core_service_outage)
    db_connection_usage_pct = _as_number(db_connection_usage_pct)
    duration_minutes = _as_number(duration_minutes)
    if core_service_outage:
        return {
            "severity": "P1",
            "rule": "SLA P1: core API or service outage (requests failing for users).",
        }
    if (
        db_connection_usage_pct is not None
        and duration_minutes is not None
        and db_connection_usage_pct > DB_EXHAUSTION_PCT
        and duration_minutes > DB_EXHAUSTION_MINUTES
    ):
        return {
            "severity": "P1",
            "rule": (
                f"SLA P1: database connections above {DB_EXHAUSTION_PCT}% "
                f"for over {DB_EXHAUSTION_MINUTES} minutes."
            ),
        }
    return {
        "severity": "P2",
        "rule": "SLA P2: degraded service (for example high latency) with no core outage.",
    }
