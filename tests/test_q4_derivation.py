"""
Regression test for the Q4/FY-mixing bug found while running derived_metrics
against real SEC data. Most filers (Nike included) never submit a standalone
Q4 10-Q, so raw data only has Q1/Q2/Q3 plus one annual 'FY' total. The old
metrics_views.sql pivoted every reported period (including 'FY') into one
row each and fed all of them straight into a trailing-4-ROWS window for TTM
figures, so the window sometimes summed three quarters plus a full annual
total instead of four real quarters. inventory_turnover_ttm swung wildly
(6.32 -> 2.79 -> 1.83 -> 4.10 -> 5.30) depending on which four rows happened
to be chronologically last.

The fix (see src/transform/metrics_views.sql): quarterly_metrics now derives
an explicit Q4 = FY - (Q1+Q2+Q3) for flow metrics whenever a real Q4 wasn't
separately filed, uses the FY-tagged balance directly for instant/balance-
sheet metrics (it already IS the Q4-end snapshot), and never exposes a
standalone 'FY' row to derived_metrics. A new `is_derived` column marks
which Q4 rows were computed vs. actually reported.

This test hand-builds a synthetic 2-year fixture where:
  - FY2023 has no real Q4 filing -> Q4 must be derived from FY - (Q1+Q2+Q3).
  - FY2024 has a real Q4 filing (alongside its own FY total) -> the reported
    Q4 must win, not get overwritten by a derived value.
and hand-verifies the exact expected numbers, including a TTM window that
crosses the FY2023 -> FY2024 boundary through the derived quarter.

Run with: python3 tests/test_q4_derivation.py
Requires DATABASE_URL in .env pointing at a reachable Postgres.
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
load_dotenv()

from src.etl.load_to_postgres import apply_schema, upsert_company, upsert_facts

TEST_CIK = "9999999998"  # deliberately fake, won't collide with real CIKs or other tests
TEST_TICKER = "Q4TEST"

REVENUE_TAG = "RevenueFromContractWithCustomerExcludingAssessedTax"
COGS_TAG = "CostOfGoodsAndServicesSold"
INVENTORY_TAG = "InventoryNet"


def _period_facts(fiscal_year, fiscal_period, period_start, period_end, form, filed_date,
                   revenue=None, cost_of_revenue=None, inventory=None):
    # period_start only applies to duration (flow) facts, revenue and
    # cost_of_revenue, never to inventory, which is instant (a point-in-
    # time balance). metrics_views.sql uses (period_end - period_start) to
    # tell a genuine annual total apart from a same-filing quarterly
    # fragment mislabeled 'FY' (see the duration_days comment there), so
    # this needs to be realistic for the FY rows to actually exercise that.
    facts = []
    for tag, value, has_duration in [
        (REVENUE_TAG, revenue, True), (COGS_TAG, cost_of_revenue, True), (INVENTORY_TAG, inventory, False),
    ]:
        if value is None:
            continue
        facts.append({
            "tag": tag, "unit": "USD", "period_start": period_start if has_duration else None,
            "period_end": period_end, "fiscal_year": fiscal_year, "fiscal_period": fiscal_period,
            "form": form, "filed_date": filed_date, "value": value, "frame": None,
        })
    return facts


def main():
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    apply_schema(conn)
    upsert_company(conn, TEST_CIK, TEST_TICKER, "Q4 DERIVATION TEST CO", "3949", "test", "apparel")

    facts = []
    # FY2023: only Q1/Q2/Q3 plus an annual FY total filed, no standalone Q4.
    facts += _period_facts(2023, "Q1", date(2023, 1, 1), date(2023, 3, 31), "10-Q", date(2023, 4, 20),
                            revenue=100, cost_of_revenue=60, inventory=50)
    facts += _period_facts(2023, "Q2", date(2023, 4, 1), date(2023, 6, 30), "10-Q", date(2023, 7, 20),
                            revenue=110, cost_of_revenue=65, inventory=55)
    facts += _period_facts(2023, "Q3", date(2023, 7, 1), date(2023, 9, 30), "10-Q", date(2023, 10, 20),
                            revenue=120, cost_of_revenue=70, inventory=60)
    facts += _period_facts(2023, "FY", date(2023, 1, 1), date(2023, 12, 31), "10-K", date(2024, 2, 15),
                            revenue=460, cost_of_revenue=270, inventory=65)

    # FY2024: a real Q4 10-Q was filed, alongside the usual FY total.
    facts += _period_facts(2024, "Q1", date(2024, 1, 1), date(2024, 3, 31), "10-Q", date(2024, 4, 20),
                            revenue=130, cost_of_revenue=76, inventory=68)
    facts += _period_facts(2024, "Q2", date(2024, 4, 1), date(2024, 6, 30), "10-Q", date(2024, 7, 20),
                            revenue=140, cost_of_revenue=80, inventory=69)
    facts += _period_facts(2024, "Q3", date(2024, 7, 1), date(2024, 9, 30), "10-Q", date(2024, 10, 20),
                            revenue=150, cost_of_revenue=85, inventory=70)
    facts += _period_facts(2024, "Q4", date(2024, 10, 1), date(2024, 12, 31), "10-Q", date(2025, 1, 20),
                            revenue=160, cost_of_revenue=90, inventory=70)
    facts += _period_facts(2024, "FY", date(2024, 1, 1), date(2024, 12, 31), "10-K", date(2025, 2, 15),
                            revenue=580, cost_of_revenue=331, inventory=70)

    n = upsert_facts(conn, TEST_CIK, facts)
    print(f"Upserted {n} fact rows for {TEST_TICKER}.")

    views_sql_path = REPO_ROOT / "src" / "transform" / "metrics_views.sql"
    with conn.cursor() as cur:
        cur.execute(views_sql_path.read_text())
    conn.commit()

    with conn.cursor() as cur:
        # No standalone 'FY' row should ever reach quarterly_metrics: exactly
        # 8 rows (Q1-Q4 x 2 years), the FY2023 Q4 one synthesized.
        cur.execute("""
            SELECT fiscal_year, fiscal_period, is_derived FROM quarterly_metrics
            WHERE ticker = %s ORDER BY period_end
        """, (TEST_TICKER,))
        rows = cur.fetchall()
        assert len(rows) == 8, f"expected 8 quarterly rows (no leaked FY row), got {rows}"
        expected_periods = [
            (2023, "Q1", False), (2023, "Q2", False), (2023, "Q3", False), (2023, "Q4", True),
            (2024, "Q1", False), (2024, "Q2", False), (2024, "Q3", False), (2024, "Q4", False),
        ]
        assert rows == expected_periods, f"expected {expected_periods}, got {rows}"
        print("Row shape + is_derived flags OK:", rows)

        cur.execute("""
            SELECT fiscal_year, fiscal_period, is_derived, revenue, cost_of_revenue, inventory,
                   gross_margin_pct, inventory_turnover_ttm, revenue_yoy_growth_pct
            FROM derived_metrics WHERE ticker = %s ORDER BY period_end
        """, (TEST_TICKER,))
        metrics = {(r[0], r[1]): r for r in cur.fetchall()}
        for r in metrics.values():
            print(r)

        # FY2023 Q4 was derived: revenue = 460 - (100+110+120) = 130,
        # cost_of_revenue = 270 - (60+65+70) = 75, inventory = FY's own
        # balance (65) copied straight through, not subtracted.
        fy23_q4 = metrics[(2023, "Q4")]
        assert fy23_q4[2] is True, "FY2023 Q4 should be marked is_derived"
        assert float(fy23_q4[3]) == 130, fy23_q4
        assert float(fy23_q4[4]) == 75, fy23_q4
        assert float(fy23_q4[5]) == 65, fy23_q4
        gross_margin_2023q4 = float(fy23_q4[6])
        assert abs(gross_margin_2023q4 - 42.31) < 0.01, gross_margin_2023q4
        print("FY2023 Q4 derivation OK (revenue=130, COGS=75, inventory=65).")

        # FY2024 Q4 was actually filed, so it must use the reported values
        # (160/90) and not get silently overwritten by a derived computation.
        fy24_q4 = metrics[(2024, "Q4")]
        assert fy24_q4[2] is False, "FY2024 Q4 was reported, should not be marked is_derived"
        assert float(fy24_q4[3]) == 160, fy24_q4
        assert float(fy24_q4[4]) == 90, fy24_q4
        print("FY2024 Q4 reported-value precedence OK (revenue=160, COGS=90).")

        # TTM inventory turnover at FY2023 Q4: COGS_ttm = 60+65+70+75 (derived) = 270,
        # inventory = 65 -> 270/65 = 4.15. This trailing window is exactly the
        # kind of calculation that used to blow up when a raw 'FY' row (COGS=270,
        # the SAME year's full total) could get pulled into a 4-row window
        # alongside quarterly figures instead of the derived single quarter.
        turnover_2023q4 = float(fy23_q4[7])
        assert abs(turnover_2023q4 - 4.15) < 0.01, turnover_2023q4
        print(f"FY2023 Q4 TTM inventory turnover OK: {turnover_2023q4}")

        # TTM inventory turnover at FY2024 Q4 (all 4 quarters actually reported):
        # COGS_ttm = 76+80+85+90 = 331, inventory = 70 -> 331/70 = 4.73.
        turnover_2024q4 = float(fy24_q4[7])
        assert abs(turnover_2024q4 - 4.73) < 0.01, turnover_2024q4
        print(f"FY2024 Q4 TTM inventory turnover OK: {turnover_2024q4}")

        # YoY growth at 2024 Q1 (5th chronological row) should compare against
        # 2023 Q1 (1st row) via LAG(4). This only lines up correctly if the
        # derived FY2023 Q4 row sits in the sequence as one row, not zero
        # (leaked out) or two (both a derived Q4 and a raw FY row).
        fy24_q1 = metrics[(2024, "Q1")]
        yoy_2024q1 = float(fy24_q1[8])
        assert abs(yoy_2024q1 - 30.0) < 0.01, yoy_2024q1
        print(f"YoY growth alignment across the derived-Q4 boundary OK: {yoy_2024q1}%")

    # Clean up test fixture data so it doesn't pollute the real dataset.
    with conn.cursor() as cur:
        cur.execute("DELETE FROM financial_facts WHERE cik = %s", (TEST_CIK,))
        cur.execute("DELETE FROM companies WHERE cik = %s", (TEST_CIK,))
    conn.commit()
    conn.close()
    print("\nAll Q4-derivation checks passed.")


if __name__ == "__main__":
    main()
