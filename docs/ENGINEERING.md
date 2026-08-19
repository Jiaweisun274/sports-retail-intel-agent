# Engineering deep dive

This is the technical companion to the top-level [README](../README.md).
This document is for anyone who wants to know how it actually works:
architecture, the three guardrail layers, real bugs found and fixed during
testing, and how to run it yourself.

## Architecture

```
SEC EDGAR XBRL API                 Postgres                        Agent layer
(company facts, free,       ┌──────────────────┐          ┌─────────────────────────┐
 public, no license   ───►  │ financial_facts   │          │ sports_intel_readonly   │
 restrictions)              │ (raw XBRL facts,  │  SELECT  │ role: SELECT on 2 views │
                             │  tagged with a    │  only    │ only, nothing else      │
src/etl/load_to_postgres.py │  canonical        │ ───────► │                          │
(idempotent, re-runnable)   │  `concept`)        │          │ src/agent/tools.py       │
                             └──────────────────┘          │  get_schema / run_sql    │
                                      │                     │ src/agent/guardrails.py  │
                                      ▼                     │  SELECT-only validator,  │
                             ┌──────────────────┐           │  read-only txn, 5s       │
                             │ quarterly_metrics │           │  timeout, row cap        │
                             │ derived_metrics   │           └────────────┬────────────┘
                             │ (SQL views:       │                        │
                             │  gross margin %,  │             ┌──────────▼───────────┐
                             │  inventory        │             │ src/agent/agent.py    │
                             │  turnover, DIO,    │             │ dispatches to either  │
                             │  YoY/QoQ growth)   │             │ provider (see below)  │
                             └──────────────────┘             └──────────┬───────────┘
src/transform/metrics_views.sql                                          │
                                                     ┌──────────────────────┼─────────────────────┐
                                                     ▼                                              ▼
                                          src/app/app.py (Streamlit)          src/scheduled/anomaly_scan.py
                                          interactive chat + reasoning trace   runs on a schedule (GitHub
                                                                                Actions, see .github/workflows/),
                                                                                writes docs/watch_memos/*.md
```

### Provider-agnostic agent layer

`src/agent/agent.py` is a thin dispatcher. It reads `LLM_PROVIDER` from
`.env` (`anthropic` or `openai`) and delegates to
`src/agent/providers/anthropic_provider.py` or `openai_provider.py`. Both
implement the identical public signature (`ask(question, model=None) ->
AgentResult`) and the identical tool-use loop shape (call `get_schema` /
`run_sql`, feed results back, repeat until the model has enough to answer),
against the same `TOOL_DEFINITIONS`. Only the wire format differs. Each
provider's SDK has its own shape for tool definitions, tool-call requests,
and tool-result messages, and that's exactly what's isolated inside each
provider file. Nothing else in the codebase (guardrails, SQL layer,
Streamlit UI, scheduled scan) knows or cares which provider actually
answered a question. `tests/test_provider_dispatch.py` proves the routing
works correctly for both, with the actual API calls mocked out.

## Guardrails (three independent layers)

An LLM writing SQL against a real database needs more than "please only
write SELECT statements" in the system prompt. This project has three
layers, so that any one of them failing on its own doesn't matter:

1. **Database-level**: the agent connects as `sports_intel_readonly`, a
   Postgres role that has `SELECT` on exactly two views
   (`quarterly_metrics`, `derived_metrics`) and nothing else. No access to
   raw tables, no write privileges anywhere, enforced by Postgres itself.
   `tests/test_tools_readonly.py` proves this by trying to `DELETE` as that
   role and confirming Postgres refuses.
2. **Transaction-level**: every query runs inside an explicit read-only
   transaction with a 5-second `statement_timeout`, so even a query that
   slipped past validation (e.g. `SELECT pg_sleep(100)`, which is
   syntactically a valid SELECT) can't hang the connection or be used for a
   denial-of-service.
3. **Application-level**: `src/agent/guardrails.py` parses the query with
   `sqlparse`, rejects anything that isn't a single `SELECT`/`WITH`
   statement, rejects a blocklist of dangerous keywords, and injects a row
   `LIMIT` if the query doesn't have one. `tests/test_guardrails.py` covers
   13 cases including stacked statements, semicolon injection, and the
   `pg_sleep` case specifically, to show *which* layer actually catches it
   (layer 2, not layer 3, as it turns out).

## A real question, end to end

Everything above is easier to believe with an actual run attached. This is
a real session against the live database (`LLM_PROVIDER=openai`), not a
scripted demo.

**Question:** "Which apparel company improved inventory turnover the most
over the last 8 quarters, and did gross margin follow?"

**Tool call 1, `get_schema`**: looks up the columns on `quarterly_metrics`
and `derived_metrics` before writing any SQL. The agent has no hardcoded
knowledge of the schema.

**Tool call 2, `run_sql`**:
```sql
SELECT ticker, fiscal_year, fiscal_period, inventory_turnover_ttm
FROM derived_metrics
WHERE ticker IN ('NKE', 'UAA', 'DKS')
ORDER BY period_end DESC LIMIT 32;
```

**Tool call 3, `run_sql`**:
```sql
SELECT ticker, fiscal_year, fiscal_period, gross_margin_pct
FROM derived_metrics
WHERE ticker IN ('NKE', 'UAA', 'DKS')
ORDER BY period_end DESC LIMIT 32;
```

**Answer** (verbatim):

> Over the last eight quarters, Under Armour (UAA) improved its inventory
> turnover the most, from 1.71 in Q3 2025 to 2.37 in Q1 2027, an increase of
> 0.66. Meanwhile, Nike (NKE) experienced a decrease, starting at 3.68 in Q3
> 2026 and dropping to 3.53 by Q4 2026, while Dick's Sporting Goods (DKS)
> showed some improvement as well.
>
> Regarding gross margin, Under Armour recorded a gross margin percentage of
> 54.09 in Q1 2027, rising from 44.42 in Q3 2026. Nike's gross margin was
> 49.15 in Q4 2026, a slight improvement from 40.16 in Q3 2026, while DKS
> had a margin of 32.59 in Q1 2026, showing less growth.
>
> This indicates that Under Armour improved both inventory turnover and
> gross margin significantly.

(Ask it again and you may get a different but equally grounded answer. The
model isn't deterministic, and "last 8 quarters" can anchor to slightly
different windows. What's constant is that every number it states traces
back to an actual `run_sql` result, not something recalled or guessed.)

A bug this run exposed, on the way to the clean version above: the first
attempt filtered `WHERE name IN ('Nike', 'Under Armour', ...)`. That's a
reasonable guess given how the system prompt refers to the companies in
prose, but it got zero rows back on all four queries it tried, because
`name` holds each company's full SEC-registered legal name (`"NIKE, Inc."`,
`"DICK'S Sporting Goods, Inc."`), not the casual names people actually say.
Rather than double-checking that assumption, the agent concluded the data simply didn't
exist and told the user so. Fixed in `src/agent/types.py`'s `SYSTEM_PROMPT`:
it now says explicitly to filter by `ticker` (the exact symbols are listed),
that `name` won't match casual usage, and that a query returning zero rows
unexpectedly is a reason to re-check the filter, not to conclude the data is
missing.

## A bug found during testing, and why it's left in

`tests/test_anomaly_scan.py` plants a synthetic anomaly (a company's gross
margin dropping from a steady ~45% to 30% in one quarter, against 8 prior
quarters of perfectly stable history) and checks the scanner catches it.

The first version didn't. A raw z-score approach fails in a specific,
non-obvious way: a perfectly stable 8-quarter history produces a `stddev`
of exactly 0, which makes `(value - mean) / stddev` mathematically
undefined. The query silently filtered the row out via `WHERE
hist_stddev > 0`, which is the exact opposite of what should happen when a
metric that's *never* moved suddenly does. At the same time, a different, very
stable metric (YoY revenue growth) got flagged as "1.74 standard deviations
away" for a practically meaningless 0.09-percentage-point wobble, because
its tiny-but-nonzero natural variance made the z-score numerically
unstable.

The fix (`src/scheduled/anomaly_scan.py`): fall back to a plain materiality
check (is the latest value at least 10% away from history in relative
terms?) when historical variance is too small for a z-score to mean
anything, and require even a valid z-score flag to additionally represent a
3% relative move or more. That filters out noise that's statistically
significant but practically trivial on very stable series. Both the
original failure and the fix are left visible in the test and the code
comments rather than cleaned up, since the actual reasoning behind the fix
seemed more worth keeping than a version that just quietly works.

## Running this yourself

This was built and tested in a sandboxed dev environment that can reach
`pypi.org` but not `sec.gov`, so the ETL and derived-metrics logic were
verified against a realistic fixture (`tests/test_etl_and_metrics.py`,
`tests/test_anomaly_scan.py`) and the guardrail/DB-privilege logic was
verified against a real local Postgres instance
(`tests/test_guardrails.py`, `tests/test_tools_readonly.py`). The one thing
that needs to run somewhere with normal internet access is the actual SEC
EDGAR pull, plus anything that calls an LLM API needs your own key.

```bash
# 1. Postgres (either works)
docker compose up -d
# or, if you have Postgres installed locally:
createuser sports_intel_app --createdb --pwprompt
createdb sports_retail_intel -O sports_intel_app

# 2. Python deps
pip install -r requirements.txt

# 3. Config
cp .env.example .env
# set LLM_PROVIDER to "anthropic" or "openai", fill in the matching API key,
# and set SEC_EDGAR_USER_AGENT

# 4. Pull real data and apply the derived-metrics views
python -m src.etl.load_to_postgres
psql "$DATABASE_URL" -f src/transform/metrics_views.sql

# 5. Run the tests (fixture-based ETL/guardrail/dispatch tests need no API
#    key; only a live agent.ask() call needs a real key for whichever
#    provider you set)
python tests/test_guardrails.py
python tests/test_etl_and_metrics.py
python tests/test_tools_readonly.py
python tests/test_anomaly_scan.py
python tests/test_provider_dispatch.py

# 6. Try the agent
streamlit run src/app/app.py

# 7. Try the scheduled scan manually
python -m src.scheduled.anomaly_scan
```

`.github/workflows/scheduled_scan.yml` runs steps 4 and 7 weekly and commits
any new watch memo to `docs/watch_memos/` on its own, without anyone
triggering it.
