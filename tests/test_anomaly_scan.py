"""
Validates the deterministic z-score anomaly-detection SQL against a
synthetic multi-quarter dataset with a deliberately planted anomaly, so we
know find_anomalies() actually catches what it's supposed to (and doesn't
flag normal variation). Does not call the LLM; draft_watch_memo() needs a
real ANTHROPIC_API_KEY and is exercised separately (see README).
"""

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
from src.scheduled.anomaly_scan import find_anomalies

TEST_CIK = "9999999998"
TEST_TICKER = "ANOMCO"


def make_fact(tag, concept, unit, value, fy, fp, period_end_str, form="10-Q"):
    return {
        "tag": tag, "unit": unit,
        "period_start": None, "period_end": date.fromisoformat(period_end_str),
        "fiscal_year": fy, "fiscal_period": fp, "form": form,
        "filed_date": date.fromisoformat(period_end_str), "value": value, "frame": None,
    }


def build_synthetic_facts():
    """8 quarters of steady ~45% gross margin, then a 9th quarter where
    gross margin plunges to 30%, which should trip the z-score threshold."""
    quarters = [
        ("2022-08-31", 2022, "Q4"), ("2022-11-30", 2023, "Q1"),
        ("2023-02-28", 2023, "Q2"), ("2023-05-31", 2023, "Q3"),
        ("2023-08-31", 2023, "Q4"), ("2023-11-30", 2024, "Q1"),
        ("2024-02-29", 2024, "Q2"), ("2024-05-31", 2024, "Q3"),
        ("2024-08-31", 2024, "Q4"),  # anomaly quarter
    ]
    facts = []
    for i, (period_end, fy, fp) in enumerate(quarters):
        revenue = 1_000_000_000 + i * 10_000_000  # mild steady growth
        if i < len(quarters) - 1:
            cogs = revenue * 0.55  # ~45% gross margin, steady
        else:
            cogs = revenue * 0.70  # anomaly: margin craters to ~30%
        facts.append(make_fact("Revenues", "revenue", "USD", revenue, fy, fp, period_end))
        facts.append(make_fact("CostOfGoodsAndServicesSold", "cost_of_revenue", "USD", cogs, fy, fp, period_end))
        facts.append(make_fact("InventoryNet", "inventory", "USD", 300_000_000, fy, fp, period_end))
    return facts


def main():
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    apply_schema(conn)
    upsert_company(conn, TEST_CIK, TEST_TICKER, "ANOMALY TEST CO", "3949", "test", "apparel")

    # Concept mapping happens in the ETL loader via concept_for_tag(tag), but
    # here we've already set concept explicitly via make_fact's tag names --
    # upsert_facts still calls concept_for_tag internally, so this exercises
    # the real path, not a shortcut.
    n = upsert_facts(conn, TEST_CIK, build_synthetic_facts())
    print(f"Loaded {n} synthetic facts for {TEST_TICKER}.")

    with conn.cursor() as cur:
        views_sql = (REPO_ROOT / "src" / "transform" / "metrics_views.sql").read_text()
        cur.execute(views_sql)
        conn.commit()

    anomalies = find_anomalies()
    print(f"Found {len(anomalies)} anomalies:")
    for a in anomalies:
        print(" ", a)

    matches = [a for a in anomalies if a.ticker == TEST_TICKER and a.metric == "gross_margin_pct"]
    assert matches, "expected the planted gross-margin anomaly to be detected"
    assert matches[0].pct_deviation < 0, "margin dropped, so pct_deviation should be negative"
    print("\nPlanted anomaly correctly detected:", matches[0])

    noise_flags = [a for a in anomalies if a.ticker == TEST_TICKER and a.metric == "revenue_yoy_growth_pct"]
    assert not noise_flags, (
        f"revenue_yoy_growth_pct should NOT be flagged, it's a <3% relative wobble "
        f"on an artificially stable series, exactly the false-positive case the "
        f"materiality floor exists to filter out. Got: {noise_flags}"
    )
    print("Noise-driven false positive correctly suppressed (revenue_yoy_growth_pct not flagged).")

    # Clean up
    with conn.cursor() as cur:
        cur.execute("DELETE FROM financial_facts WHERE cik = %s", (TEST_CIK,))
        cur.execute("DELETE FROM companies WHERE cik = %s", (TEST_CIK,))
    conn.commit()
    conn.close()
    print("\nAnomaly-detection check passed.")


if __name__ == "__main__":
    main()
