"""
Thin client for SEC EDGAR's public XBRL "company facts" API.

Docs: https://www.sec.gov/edgar/sec-api-documentation

Two endpoints matter here:
  - https://www.sec.gov/files/company_tickers.json
        Ticker -> CIK lookup table, refreshed periodically by SEC.
  - https://data.sec.gov/api/xbrl/companyfacts/CIK{10-digit}.json
        Every XBRL fact a company has ever reported, across all filings.

SEC's fair-access rules require a descriptive User-Agent identifying the
requester (name + contact email) and ask that automated tools stay under
~10 requests/second. We're pulling six companies once (plus occasional
refreshes), so we go far slower than that ceiling on purpose.
"""

from __future__ import annotations

import time
import logging
from datetime import date, datetime

import requests
from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
REQUEST_DELAY_SECONDS = 0.3  # stay well under SEC's rate limits


def _headers(user_agent: str) -> dict:
    if not user_agent or "@" not in user_agent:
        raise ValueError(
            "SEC_EDGAR_USER_AGENT must be set to 'Your Name your.email@example.com' "
            "per SEC's fair-access policy. See .env.example."
        )
    return {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, min=2, max=20))
def _get_json(url: str, user_agent: str) -> dict:
    resp = requests.get(url, headers=_headers(user_agent), timeout=30)
    resp.raise_for_status()
    return resp.json()


def build_ticker_to_cik_map(user_agent: str) -> dict[str, str]:
    """Returns {TICKER: zero-padded-10-digit-CIK}."""
    data = _get_json(TICKERS_URL, user_agent)
    out = {}
    for entry in data.values():
        ticker = entry["ticker"].upper()
        cik = str(entry["cik_str"]).zfill(10)
        out[ticker] = cik
    return out


def fetch_company_facts(cik: str, user_agent: str) -> dict:
    url = COMPANY_FACTS_URL.format(cik=cik)
    time.sleep(REQUEST_DELAY_SECONDS)
    return _get_json(url, user_agent)


def _parse_fiscal_period(fp: str) -> str:
    # EDGAR uses 'Q1','Q2','Q3','Q4','FY' already, so just pass it through (default FY).
    return fp if fp in {"Q1", "Q2", "Q3", "Q4", "FY"} else "FY"


def iter_us_gaap_facts(company_facts_json: dict, wanted_tags: set[str]):
    """
    Yields normalized fact dicts for every (tag, unit, item) triple under the
    us-gaap taxonomy whose tag is in `wanted_tags`, restricted to 10-Q/10-K
    filings (skip amendments, other forms).

    Each yielded dict has: tag, unit, period_start, period_end, fiscal_year,
    fiscal_period, form, filed_date, value, frame, accn.
    """
    facts = company_facts_json.get("facts", {}).get("us-gaap", {})
    for tag, tag_data in facts.items():
        if tag not in wanted_tags:
            continue
        units = tag_data.get("units", {})
        for unit, items in units.items():
            for item in items:
                form = item.get("form")
                if form not in {"10-Q", "10-K"}:
                    continue
                period_end_raw = item.get("end")
                if not period_end_raw:
                    continue
                period_start_raw = item.get("start")
                filed_raw = item.get("filed")
                yield {
                    "tag": tag,
                    "unit": unit,
                    "period_start": _to_date(period_start_raw),
                    "period_end": _to_date(period_end_raw),
                    "fiscal_year": item.get("fy"),
                    "fiscal_period": _parse_fiscal_period(item.get("fp", "FY")),
                    "form": form,
                    "filed_date": _to_date(filed_raw),
                    "value": item.get("val"),
                    "frame": item.get("frame"),
                    "accn": item.get("accn"),
                }


def _to_date(s: str | None) -> date | None:
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()
