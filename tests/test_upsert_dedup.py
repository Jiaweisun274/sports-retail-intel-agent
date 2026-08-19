"""
Regression test for a real bug found while running the ETL against actual
SEC EDGAR data (not caught by the earlier fixture, which had no duplicate
facts): SEC sometimes reports the same (tag, unit, period_end,
fiscal_period, form, filed_date) combination more than once within a single
company-facts payload, which crashes a naive ON CONFLICT DO UPDATE batch
with a CardinalityViolation. upsert_facts() now de-duplicates before
building the batch. This test proves that actually works, using the exact
kind of duplicate that triggered the crash.
"""

import sys
from datetime import date
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
load_dotenv()

import os

from src.etl.load_to_postgres import apply_schema, upsert_company, upsert_facts

TEST_CIK = "9999999997"
TEST_TICKER = "DUPCO"


def _fact(value, frame=None):
    return {
        "tag": "InventoryNet", "unit": "USD", "period_start": None,
        "period_end": date(2024, 8, 31), "fiscal_year": 2024, "fiscal_period": "Q4",
        "form": "10-Q", "filed_date": date(2024, 9, 20), "value": value, "frame": frame,
    }


def main():
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    apply_schema(conn)
    upsert_company(conn, TEST_CIK, TEST_TICKER, "DUP TEST CO", "3949", "test", "apparel")

    # Two facts with an IDENTICAL conflict-target key but different values --
    # this is exactly the shape of duplicate SEC EDGAR returned for NKE.
    facts = [_fact(500_000_000, frame="CY2024Q3I"), _fact(500_000_001, frame=None)]
    n = upsert_facts(conn, TEST_CIK, facts)
    assert n == 1, f"expected duplicates to collapse to 1 row, got {n}"

    with conn.cursor() as cur:
        cur.execute("SELECT value, frame FROM financial_facts WHERE cik = %s", (TEST_CIK,))
        row = cur.fetchone()
        assert row is not None
        print("Stored row after dedup:", row)

    with conn.cursor() as cur:
        cur.execute("DELETE FROM financial_facts WHERE cik = %s", (TEST_CIK,))
        cur.execute("DELETE FROM companies WHERE cik = %s", (TEST_CIK,))
    conn.commit()
    conn.close()
    print("\nDuplicate-fact collapse check passed.")


if __name__ == "__main__":
    main()