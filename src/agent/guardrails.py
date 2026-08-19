"""
Guardrails for letting an LLM-written SQL query touch a real database.

Three independent layers, on purpose. Any one of them failing shouldn't be
enough to cause damage:

  1. DB-level: the agent connects as `sports_intel_readonly`, a role that
     only has SELECT on the two derived views (quarterly_metrics,
     derived_metrics). See GRANTs at the bottom of
     src/transform/metrics_views.sql. It has no privileges on raw tables and
     no write privileges anywhere.
  2. Transaction-level: every query runs inside an explicit
     `SET TRANSACTION READ ONLY` transaction with a short statement_timeout,
     so even a query the app-layer validator missed can't write or hang.
  3. App-level (this file): reject anything that isn't a single SELECT/WITH
     statement, reject dangerous keywords appearing anywhere in the text,
     and cap result size with an enforced LIMIT.

This is meant to be legible in an interview, not just functional. Each
layer is independently explainable as "what happens if this one fails."
"""

from __future__ import annotations

import re

import sqlparse

MAX_ROWS = 500
STATEMENT_TIMEOUT_MS = 5000

_BLOCKED_KEYWORDS = [
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "GRANT",
    "REVOKE", "CREATE", "COPY", "CALL", "VACUUM", "REINDEX", "LISTEN",
    "NOTIFY", "EXECUTE", "DO", "SET", "RESET", "MERGE", "LOCK",
]
# Word-boundary match so e.g. a column literally named "created_at" isn't blocked.
_BLOCKED_PATTERN = re.compile(
    r"\b(" + "|".join(_BLOCKED_KEYWORDS) + r")\b", re.IGNORECASE
)


class UnsafeQueryError(ValueError):
    pass


def validate_and_prepare(sql: str) -> str:
    """Raises UnsafeQueryError if the query isn't a safe single SELECT.
    Otherwise returns the query with a row LIMIT enforced."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise UnsafeQueryError("Empty query.")

    statements = sqlparse.parse(cleaned)
    if len(statements) != 1:
        raise UnsafeQueryError(
            f"Expected exactly one SQL statement, got {len(statements)}. "
            "Stacked/multiple statements are not allowed."
        )

    stmt = statements[0]
    first_token = stmt.token_first(skip_cm=True)
    stmt_start = (first_token.value or "").upper() if first_token else ""
    if stmt_start not in ("SELECT", "WITH"):
        raise UnsafeQueryError(
            f"Only SELECT (or WITH ... SELECT) statements are allowed, got statement "
            f"starting with '{stmt_start}'."
        )

    match = _BLOCKED_PATTERN.search(cleaned)
    if match:
        raise UnsafeQueryError(f"Query contains a disallowed keyword: {match.group(1)}")

    if ";" in cleaned:
        raise UnsafeQueryError("Query contains a stray ';'; stacked statements are not allowed.")

    if not re.search(r"\bLIMIT\b", cleaned, re.IGNORECASE):
        cleaned = f"{cleaned}\nLIMIT {MAX_ROWS}"

    return cleaned
