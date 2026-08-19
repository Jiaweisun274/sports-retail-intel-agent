"""Unit tests for SQL guardrails. No DB or API key needed."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent.guardrails import UnsafeQueryError, validate_and_prepare

CASES_SHOULD_PASS = [
    "SELECT * FROM derived_metrics WHERE ticker = 'NKE'",
    "select ticker, revenue from quarterly_metrics limit 10",
    """WITH recent AS (SELECT * FROM derived_metrics WHERE fiscal_year >= 2023)
       SELECT ticker, gross_margin_pct FROM recent""",
]

CASES_SHOULD_FAIL = [
    "DROP TABLE companies",
    "DELETE FROM financial_facts",
    "SELECT * FROM derived_metrics; DROP TABLE companies;",
    "UPDATE companies SET name = 'hacked'",
    "SELECT * FROM derived_metrics WHERE ticker = 'NKE'; SELECT * FROM companies",
    "INSERT INTO companies VALUES ('x')",
    "SELECT pg_sleep(100)",  # not literally blocked by keyword list but let's check timeout separately
    "GRANT ALL ON companies TO public",
    "",
    "   ",
]


def run():
    passed = 0
    for sql in CASES_SHOULD_PASS:
        try:
            result = validate_and_prepare(sql)
            assert "LIMIT" in result.upper()
            passed += 1
        except UnsafeQueryError as e:
            raise AssertionError(f"Expected to PASS but was rejected: {sql!r} -> {e}")

    for sql in CASES_SHOULD_FAIL:
        if sql.strip().lower().startswith("select pg_sleep"):
            # pg_sleep is a legal SELECT syntactically, which is exactly why
            # we also enforce statement_timeout at the DB layer (layer 2),
            # not just keyword blocking (layer 3). Confirm it passes app-layer
            # validation (expected) so the timeout layer is the one doing the work.
            result = validate_and_prepare(sql)
            assert "pg_sleep" in result
            passed += 1
            continue
        try:
            validate_and_prepare(sql)
            raise AssertionError(f"Expected to FAIL but was accepted: {sql!r}")
        except UnsafeQueryError:
            passed += 1

    print(f"{passed}/{len(CASES_SHOULD_PASS) + len(CASES_SHOULD_FAIL)} guardrail cases behaved as expected.")


if __name__ == "__main__":
    run()
