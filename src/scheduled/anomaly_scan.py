"""
The autonomous half of the project: a scheduled job (run via cron / GitHub
Actions, see README) that, with no human prompting it, scans the latest
quarter's metrics for statistically unusual moves and drafts a written watch
memo explaining what it found.

Two-stage design, deliberately:
  1. Deterministic stats (SQL, no LLM): compute each metric's z-score for the
     latest reported quarter against each company's own trailing history.
     This stage decides WHAT counts as anomalous. It's auditable and
     doesn't depend on an LLM's judgment.
  2. Agentic investigation + writing (LLM, with tools): hand the flagged
     anomalies to the same agent.ask() loop used for interactive Q&A, so it
     can pull additional context (other metrics, other companies for
     comparison) before writing the memo. Reusing the exact same tool-use
     loop as the interactive agent means there's only one code path to
     guard and reason about, not two.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from src.agent.agent import ask
from src.agent.tools import run_sql

REPO_ROOT = Path(__file__).resolve().parents[2]
MEMO_DIR = REPO_ROOT / "docs" / "watch_memos"

Z_THRESHOLD = 1.5
MIN_HISTORY_QUARTERS = 4

# Raw z-score alone is unreliable for quarterly financial ratios: a metric
# that happens to have been very stable historically (near-zero stddev)
# produces wildly inflated, numerically unstable z-scores from trivial
# noise, while a metric whose history is EXACTLY constant (stddev == 0,
# which happens more often than you'd think with ratio metrics over a short
# window) makes z undefined and silently drops a genuine, large anomaly.
# So: only trust a z-score when the historical stddev is at least 1% of the
# historical mean (a "there was real variance to measure against" floor).
# Below that floor, fall back to a plain materiality check (is the latest
# value >=10% away from history in relative terms?) instead of a
# statistically meaningless z. And even a valid z-score flag additionally
# has to represent a >=3% relative move, otherwise a metric that's simply
# very consistent (e.g. a stable margin) trips the threshold on rounding
# noise that no analyst would actually call an anomaly.
STDDEV_FLOOR_RATIO = 0.01
MIN_PCT_MOVE_FOR_Z_FLAG = 3.0
MIN_PCT_MOVE_WHEN_NO_VARIANCE = 10.0

# Each metric unpivoted into its own row so one query can z-score all of them
# uniformly. Kept as a Python constant (not hardcoded per-call) so adding a
# metric later is a one-line change.
_SCANNED_METRICS = [
    "gross_margin_pct",
    "inventory_turnover_ttm",
    "days_inventory_outstanding",
    "revenue_yoy_growth_pct",
    "operating_margin_pct",
    "net_margin_pct",
]

_UNPIVOT_SQL = "\nUNION ALL\n".join(
    f"SELECT ticker, period_end, fiscal_year, fiscal_period, "
    f"'{m}' AS metric, {m} AS value FROM derived_metrics"
    for m in _SCANNED_METRICS
)

ANOMALY_SCAN_SQL = f"""
WITH unpivoted AS (
{_UNPIVOT_SQL}
),
stats AS (
    SELECT *,
        AVG(value) OVER w AS hist_mean,
        STDDEV(value) OVER w AS hist_stddev,
        COUNT(value) OVER w AS hist_n,
        MAX(period_end) OVER (PARTITION BY ticker) AS latest_period_end
    FROM unpivoted
    WHERE value IS NOT NULL
    WINDOW w AS (
        PARTITION BY ticker, metric ORDER BY period_end
        ROWS BETWEEN 8 PRECEDING AND 1 PRECEDING
    )
),
scored AS (
    SELECT *,
        CASE WHEN hist_stddev >= {STDDEV_FLOOR_RATIO} * NULLIF(ABS(hist_mean), 0)
             THEN (value - hist_mean) / hist_stddev END AS z_score,
        (value - hist_mean) / NULLIF(ABS(hist_mean), 0) * 100 AS pct_deviation
    FROM stats
    WHERE period_end = latest_period_end
      AND hist_n >= {MIN_HISTORY_QUARTERS}
)
SELECT ticker, metric, period_end, fiscal_year, fiscal_period, value,
       hist_mean, hist_stddev, hist_n,
       ROUND(z_score, 2) AS z_score,
       ROUND(pct_deviation, 2) AS pct_deviation
FROM scored
WHERE (z_score IS NOT NULL
       AND ABS(z_score) >= {Z_THRESHOLD}
       AND ABS(pct_deviation) >= {MIN_PCT_MOVE_FOR_Z_FLAG})
   OR (z_score IS NULL
       AND ABS(pct_deviation) >= {MIN_PCT_MOVE_WHEN_NO_VARIANCE})
ORDER BY COALESCE(ABS(z_score), ABS(pct_deviation) / 10) DESC
LIMIT 20
"""


@dataclass
class Anomaly:
    ticker: str
    metric: str
    period_end: str
    value: float
    hist_mean: float
    hist_stddev: float
    z_score: float | None
    pct_deviation: float


def find_anomalies() -> list[Anomaly]:
    result = run_sql(ANOMALY_SCAN_SQL)
    if "error" in result:
        raise RuntimeError(f"Anomaly scan query failed: {result['error']}")
    cols = result["columns"]
    out = []
    for row in result["rows"]:
        r = dict(zip(cols, row))
        out.append(Anomaly(
            ticker=r["ticker"], metric=r["metric"], period_end=str(r["period_end"]),
            value=float(r["value"]), hist_mean=float(r["hist_mean"]),
            hist_stddev=float(r["hist_stddev"]),
            z_score=float(r["z_score"]) if r["z_score"] is not None else None,
            pct_deviation=float(r["pct_deviation"]),
        ))
    return out


def _format_anomalies_for_prompt(anomalies: list[Anomaly]) -> str:
    lines = []
    for a in anomalies:
        direction = "above" if a.pct_deviation > 0 else "below"
        if a.z_score is not None:
            basis = f"{abs(a.z_score)} standard deviations {direction} its trailing history"
        else:
            basis = (
                f"{abs(round(a.pct_deviation, 1))}% {direction} its trailing history "
                f"(that history had ~no natural variance, so a z-score isn't meaningful "
                f"here; flagged on relative-move size instead)"
            )
        lines.append(
            f"- {a.ticker} / {a.metric}: latest value {a.value} on {a.period_end}, "
            f"which is {basis} (mean {round(a.hist_mean, 2)}, stddev {round(a.hist_stddev, 4)})"
        )
    return "\n".join(lines)


def draft_watch_memo(anomalies: list[Anomaly]) -> str:
    if not anomalies:
        return "No statistically unusual metric moves this run. Nothing to flag."

    prompt = f"""The automated quarterly anomaly scan just flagged these metric \
moves as statistically unusual (|z| >= {Z_THRESHOLD} vs each company's own \
trailing {MIN_HISTORY_QUARTERS}+ quarter history):

{_format_anomalies_for_prompt(anomalies)}

Investigate using your tools. Pull related metrics for context (e.g. if \
inventory turnover moved, also check revenue growth and gross margin for the \
same company/period), and write a short watch memo. For each flagged item, \
give a one-line factual description of the move and a plausible business \
explanation (grounded in what you can see in the data, not speculation you \
can't support). End with which item, if any, seems most worth a human \
analyst's attention and why."""

    result = ask(prompt)
    return result.answer


def run(write_to_file: bool = True) -> str:
    load_dotenv()
    anomalies = find_anomalies()
    memo = draft_watch_memo(anomalies)

    if write_to_file:
        MEMO_DIR.mkdir(parents=True, exist_ok=True)
        out_path = MEMO_DIR / f"{date.today().isoformat()}.md"
        out_path.write_text(f"# Watch memo, {date.today().isoformat()}\n\n{memo}\n")
        print(f"Wrote memo to {out_path}")

    return memo


if __name__ == "__main__":
    print(run())
