"""
The two tools exposed to the LLM. Kept deliberately minimal: an agent with
five vague tools is harder to reason about (and to explain in an interview)
than one with two sharp ones.
"""

from __future__ import annotations

import os

import psycopg2
import psycopg2.extras

from src.agent.guardrails import STATEMENT_TIMEOUT_MS, UnsafeQueryError, validate_and_prepare

ALLOWED_VIEWS = ("quarterly_metrics", "derived_metrics")


def get_agent_connection():
    db_url = os.environ["AGENT_DATABASE_URL"]
    conn = psycopg2.connect(db_url)
    conn.set_session(readonly=True, autocommit=False)
    return conn


def get_schema() -> dict:
    """Returns column name/type for the two views the agent is allowed to query.
    No connection needed for the LLM tool call itself; this is intentionally
    static and cheap so the agent can call it freely to orient itself."""
    conn = get_agent_connection()
    try:
        out = {}
        with conn.cursor() as cur:
            for view in ALLOWED_VIEWS:
                cur.execute(
                    """
                    SELECT column_name, data_type
                    FROM information_schema.columns
                    WHERE table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (view,),
                )
                out[view] = [{"column": c, "type": t} for c, t in cur.fetchall()]
        return out
    finally:
        conn.close()


def run_sql(query: str) -> dict:
    """Validates and executes a read-only SQL query against the two allowed
    views. Returns {"columns": [...], "rows": [...], "row_count": n} on
    success, or {"error": "..."} on failure. Errors are handed back to the
    LLM as a tool result (not raised to the caller) so the agent can see what
    went wrong and retry with a corrected query. Watching it self-correct a
    bad query is itself part of what's worth showing."""
    try:
        safe_query = validate_and_prepare(query)
    except UnsafeQueryError as e:
        return {"error": f"Query rejected by guardrails: {e}"}

    conn = get_agent_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            cur.execute(safe_query)
            colnames = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall()
        conn.rollback()  # belt-and-suspenders: never commit, even though it's a SELECT
        return {
            "columns": colnames,
            "rows": [list(r) for r in rows],
            "row_count": len(rows),
        }
    except Exception as e:  # noqa: BLE001 (deliberately broad: hand DB errors back to the LLM)
        conn.rollback()
        return {"error": str(e)}
    finally:
        conn.close()


TOOL_DEFINITIONS = [
    {
        "name": "get_schema",
        "description": (
            "Get the column names and types of the two views you can query: "
            "quarterly_metrics (raw-ish reported figures per company per quarter) "
            "and derived_metrics (computed ratios: gross margin %, inventory "
            "turnover, days inventory outstanding, YoY/QoQ revenue growth, "
            "operating/net margin, current ratio). Call this first if you're "
            "not sure of exact column names."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "run_sql",
        "description": (
            "Run a read-only SQL SELECT query against quarterly_metrics and/or "
            "derived_metrics. Only SELECT/WITH statements are allowed; no writes, "
            "no DDL, single statement only. A LIMIT is enforced automatically if "
            "you don't include one. Returns rows as JSON, or an error message you "
            "can use to fix the query and try again."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A single read-only SQL SELECT statement."}
            },
            "required": ["query"],
        },
    },
]

TOOL_IMPLEMENTATIONS = {
    "get_schema": lambda **kwargs: get_schema(),
    "run_sql": lambda query: run_sql(query),
}
