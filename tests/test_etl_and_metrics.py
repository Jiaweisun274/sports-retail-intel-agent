"""
End-to-end test of the ETL parsing + load + derived-metrics logic, using a
hand-built fixture instead of a live SEC EDGAR call (this dev sandbox's
network doesn't reach sec.gov, see README "Running this yourself" section).

Run with: python3 tests/test_etl_and_metrics.py
Requires DATABASE_URL in .env pointing at a reachable Postgres.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.etl.concept_map import all_mapped_tags
from src.etl.edgar_client import iter_us_gaap_facts
from src.etl.load_to_postgres import apply_schema, upsert_company, upsert_facts

FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "sample_company_facts.json"
TEST_CIK = "9999999999"  # deliberately fake, won't collide with real CIKs
TEST_TICKER = "TESTCO"


def main():
    load_dotenv()
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    apply_schema(conn)

    with open(FIXTURE_PATH) as f:
        company_facts = json.load(f)

    upsert_company(conn, TEST_CIK, TEST_TICKER, "TESTCO INC", "3949",
                    "Sporting & Athletic Goods, NEC", "apparel")

    wanted = all_mapped_tags()
    facts = list(iter_us_gaap_facts(company_facts, wanted))
    assert len(facts) == 8, f"expected 8 mapped facts (4 tags x 2 periods), got {len(facts)}"

    n = upsert_facts(conn, TEST_CIK, facts)
    print(f"Upserted {n} fact rows for {TEST_TICKER}.")

    with conn.cursor() as cur:
        # Sanity check 1: tag-transition fallback. TESTCO reports revenue
        # under the legacy 'Revenues' tag in FY2017/2018, then switches to
        # 'RevenueFromContractWithCustomerExcludingAssessedTax' from FY2019
        # onward. Both should resolve to the same canonical concept.
        cur.execute("""
            SELECT tag, concept, fiscal_year, value FROM financial_facts
            WHERE cik = %s AND concept = 'revenue' ORDER BY fiscal_year
        """, (TEST_CIK,))
        rows = cur.fetchall()
        assert len(rows) == 4, f"expected 4 revenue rows, got {rows}"
        tags_seen = {r[0] for r in rows}
        assert tags_seen == {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"}, tags_seen
        print("Tag-transition fallback OK:", rows)

        # Sanity check 2: unmapped tag was NOT loaded (we only ingest concepts we know about).
        cur.execute("""
            SELECT COUNT(*) FROM financial_facts
            WHERE cik = %s AND tag = 'SomeUnmappedTagWeDontCareAbout'
        """, (TEST_CIK,))
        count = cur.fetchone()[0]
        assert count == 0, "unmapped tag should not have been ingested"
        print("Unmapped-tag exclusion OK.")

        # Apply the transform layer and check derived_metrics computes sane numbers.
        views_sql_path = REPO_ROOT / "src" / "transform" / "metrics_views.sql"
        cur.execute(views_sql_path.read_text())
        conn.commit()

        cur.execute("""
            SELECT fiscal_year, revenue, cost_of_revenue, gross_profit, gross_margin_pct,
                   inventory, revenue_yoy_growth_pct
            FROM derived_metrics WHERE ticker = %s ORDER BY fiscal_year
        """, (TEST_TICKER,))
        metrics_rows = cur.fetchall()
        for r in metrics_rows:
            print(r)

        # FY2020 row: revenue 10.65B, cost_of_revenue 5.85B -> gross profit 4.8B,
        # gross margin ~45.07%. YoY growth vs FY2019 (implicit prior via LAG 4)
        # won't populate here since we only have 4 periods total and LAG(4) needs
        # a 5th prior row, so we just check the metric that CAN be computed.
        fy2020 = next(r for r in metrics_rows if r[0] == 2020)
        gross_margin_pct = float(fy2020[4])
        assert 44.5 < gross_margin_pct < 45.5, f"unexpected gross margin: {gross_margin_pct}"
        print(f"Gross margin computation OK: {gross_margin_pct}%")

    # Clean up test fixture data so it doesn't pollute the real dataset.
    with conn.cursor() as cur:
        cur.execute("DELETE FROM financial_facts WHERE cik = %s", (TEST_CIK,))
        cur.execute("DELETE FROM companies WHERE cik = %s", (TEST_CIK,))
    conn.commit()
    conn.close()
    print("\nAll ETL + derived-metrics checks passed.")


if __name__ == "__main__":
    main()
