"""
Tests the get_schema / run_sql tools against the real DB using the
sports_intel_readonly role. Proves the DB-level privilege lockdown
actually works, not just the app-level guardrail. No API key needed.
"""

import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
load_dotenv()

from src.agent.tools import get_schema, run_sql


def main():
    schema = get_schema()
    assert "quarterly_metrics" in schema and "derived_metrics" in schema
    assert any(col["column"] == "gross_margin_pct" for col in schema["derived_metrics"])
    print("get_schema OK:", {k: len(v) for k, v in schema.items()}, "columns per view")

    # A safe query should work.
    result = run_sql("SELECT ticker, fiscal_year, gross_margin_pct FROM derived_metrics LIMIT 5")
    assert "error" not in result, result
    print("run_sql (safe) OK, row_count =", result["row_count"])

    # A write attempt should fail loudly even though it's blocked at the app
    # layer already. This test specifically checks the DB ROLE PRIVILEGE
    # layer by bypassing validate_and_prepare and hitting the DB directly.
    import psycopg2
    import os
    conn = psycopg2.connect(os.environ["AGENT_DATABASE_URL"])
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("DELETE FROM financial_facts")
                conn.commit()
                raise AssertionError("readonly role was able to DELETE, privilege lockdown failed!")
            except psycopg2.errors.InsufficientPrivilege:
                conn.rollback()
                print("DB-level privilege lockdown OK: readonly role cannot DELETE.")
    finally:
        conn.close()

    # Raw table access should also fail for the agent role (it only has
    # SELECT on the two views, not on financial_facts/companies directly).
    result = run_sql("SELECT * FROM financial_facts LIMIT 1")
    assert "error" in result, "readonly role should NOT be able to read raw financial_facts table"
    print("DB-level raw-table lockdown OK:", result["error"][:80])

    print("\nAll readonly-tool checks passed.")


if __name__ == "__main__":
    main()
