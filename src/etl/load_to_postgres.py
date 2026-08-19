"""
End-to-end ETL entrypoint: SEC EDGAR -> Postgres.

Usage:
    python -m src.etl.load_to_postgres

Reads DATABASE_URL and SEC_EDGAR_USER_AGENT from .env, applies schema.sql,
then for each ticker in companies.COMPANY_UNIVERSE looks up its CIK, pulls
full company facts, filters to the tags in concept_map, and upserts into
`companies` and `financial_facts`.

Safe to re-run: both tables upsert on their natural keys, so this is
idempotent and can be scheduled to pick up newly filed quarters.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root on path

from src.etl.companies import COMPANY_UNIVERSE
from src.etl.concept_map import TAXONOMY, all_mapped_tags, concept_for_tag
from src.etl.edgar_client import (
    build_ticker_to_cik_map,
    fetch_company_facts,
    iter_us_gaap_facts,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("etl")

REPO_ROOT = Path(__file__).resolve().parents[2]


def get_connection():
    load_dotenv()
    db_url = os.environ["DATABASE_URL"]
    return psycopg2.connect(db_url)


def apply_schema(conn):
    schema_path = REPO_ROOT / "src" / "etl" / "schema.sql"
    with open(schema_path) as f:
        ddl = f.read()
    with conn.cursor() as cur:
        cur.execute(ddl)
    conn.commit()
    logger.info("Schema applied (or already up to date).")


def upsert_company(conn, cik: str, ticker: str, name: str, sic: str | None,
                    sic_description: str | None, sector_label: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO companies (cik, ticker, name, sic, sic_description, sector_label)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (cik) DO UPDATE SET
                ticker = EXCLUDED.ticker,
                name = EXCLUDED.name,
                sic = EXCLUDED.sic,
                sic_description = EXCLUDED.sic_description,
                sector_label = EXCLUDED.sector_label,
                updated_at = now();
            """,
            (cik, ticker, name, sic, sic_description, sector_label),
        )
    conn.commit()


def upsert_facts(conn, cik: str, facts: list[dict]):
    if not facts:
        return 0
    # SEC sometimes reports the exact same (tag, unit, period_end,
    # fiscal_period, form, filed_date) combination more than once in a single
    # company-facts payload, e.g. overlapping XBRL contexts collapsed
    # together by the API. Postgres's ON CONFLICT DO UPDATE can't affect the
    # same row twice within one statement (CardinalityViolation), so we
    # de-duplicate on the same key our UNIQUE constraint uses *before*
    # building the batch. Last one seen wins, which is deterministic, even
    # though "which duplicate is more authoritative" isn't really knowable
    # from the API response alone. This is a real data-quality wrinkle in
    # SEC's data, not a bug in the ETL logic.
    deduped: dict[tuple, tuple] = {}
    skipped_dupes = 0
    for f in facts:
        if f["value"] is None or f["fiscal_year"] is None:
            continue
        key = (cik, f["tag"], f["unit"], f["period_end"], f["fiscal_period"], f["form"], f["filed_date"])
        if key in deduped:
            skipped_dupes += 1
        deduped[key] = (
            cik, TAXONOMY, f["tag"], concept_for_tag(f["tag"]), f["unit"],
            f["period_start"], f["period_end"], f["fiscal_year"], f["fiscal_period"],
            f["form"], f["filed_date"], f["value"], f["frame"],
        )
    if skipped_dupes:
        logger.info(
            "  (%d duplicate fact row(s) collapsed for %s, since SEC reported the "
            "same tag/period/filing more than once)", skipped_dupes, cik,
        )
    rows = list(deduped.values())
    if not rows:
        return 0
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO financial_facts
                (cik, taxonomy, tag, concept, unit, period_start, period_end,
                 fiscal_year, fiscal_period, form, filed_date, value, frame)
            VALUES %s
            ON CONFLICT (cik, tag, unit, period_end, fiscal_period, form, filed_date)
            DO UPDATE SET value = EXCLUDED.value, concept = EXCLUDED.concept, frame = EXCLUDED.frame;
            """,
            rows,
        )
    conn.commit()
    return len(rows)


def run():
    load_dotenv()
    user_agent = os.environ.get("SEC_EDGAR_USER_AGENT", "")
    conn = get_connection()
    apply_schema(conn)

    logger.info("Building ticker -> CIK map from SEC EDGAR...")
    ticker_to_cik = build_ticker_to_cik_map(user_agent)
    wanted_tags = all_mapped_tags()

    total_rows = 0
    for entry in COMPANY_UNIVERSE:
        ticker = entry["ticker"]
        sector_label = entry["sector_label"]
        # Explicit per-company override wins (see companies.py). SEC's
        # ticker file isn't exhaustive; e.g. Electronic Arts is entirely
        # absent from it despite being a normal, long-listed filer.
        cik = entry.get("cik") or ticker_to_cik.get(ticker)
        if not cik:
            logger.warning(
                "No CIK found for ticker %s (not in SEC's ticker file, and no "
                "override set in companies.py). Skipping.", ticker,
            )
            continue
        cik = str(cik).zfill(10)

        logger.info("Fetching company facts for %s (CIK %s)...", ticker, cik)
        company_facts = fetch_company_facts(cik, user_agent)
        name = company_facts.get("entityName", ticker)
        sic = company_facts.get("sic")
        sic_description = company_facts.get("sicDescription")

        upsert_company(conn, cik, ticker, name, sic, sic_description, sector_label)

        facts = list(iter_us_gaap_facts(company_facts, wanted_tags))
        n = upsert_facts(conn, cik, facts)
        total_rows += n
        logger.info("  -> %s: %d facts upserted (%d raw items seen)", ticker, n, len(facts))

    logger.info("Done. %d total fact rows upserted across %d companies.",
                total_rows, len(COMPANY_UNIVERSE))
    conn.close()


if __name__ == "__main__":
    run()