-- Derived analyst metrics, built entirely on the canonical `concept` column
-- so it's immune to which raw XBRL tag a given filer happened to use.
--
-- This is the ONLY layer the agent is allowed to query (see guardrails.py).
-- It never sees raw tables or raw XBRL tags directly.

-- Existing view shapes may already be applied (old columns, no is_derived).
-- CREATE OR REPLACE VIEW can't change a view's column shape in place, so we
-- drop and recreate. CASCADE takes derived_metrics with it; it's recreated
-- below.
DROP VIEW IF EXISTS derived_metrics CASCADE;
DROP VIEW IF EXISTS quarterly_metrics CASCADE;
DROP VIEW IF EXISTS _raw_period_facts CASCADE;
DROP VIEW IF EXISTS _canonical_facts CASCADE;

-- SEC's companyfacts API tags a fact's fiscal_year/fiscal_period with
-- whichever FILING reported it, not which period it actually describes.
-- Every filing's comparative column (the prior quarter or prior fiscal
-- year-end, shown alongside the current period for comparison) gets
-- re-tagged under that later filing's own fiscal_year/fiscal_period.
-- For example, NKE's 2025-05-31 fiscal-year-end inventory balance shows up
-- not just under FY2025/FY (its real period, from the FY2025 10-K), but
-- *again* under FY2026/Q1, FY2026/Q2, FY2026/Q3 and FY2026/FY (every filing
-- that came after it, each showing it as the prior-year comparator). Found
-- by diagnosing why the Q4-derivation fix below still produced duplicate
-- period_end rows under different fiscal_year/fiscal_period labels for the
-- same real quarter.
--
-- The fix: a period's true fiscal_year/fiscal_period is whichever filing
-- reported it *first* (earliest filed_date). That's always the filing the
-- period was current for; every later re-appearance of the identical
-- (period_start, period_end) is a comparative echo and gets discarded here.
-- Internal helper, not agent-visible (no GRANT below).
CREATE VIEW _canonical_facts AS
SELECT DISTINCT ON (f.cik, f.concept, f.period_start, f.period_end)
    f.cik,
    f.concept,
    f.period_start,
    f.period_end,
    f.fiscal_year,
    f.fiscal_period,
    f.form,
    f.value
FROM financial_facts f
WHERE f.concept IS NOT NULL
ORDER BY f.cik, f.concept, f.period_start, f.period_end, f.filed_date ASC;

-- One row per (company, fiscal_year, fiscal_period, form) as actually filed,
-- the concepts we care about pivoted wide. This includes standalone 'FY'
-- rows (the annual total) alongside 'Q1'/'Q2'/'Q3', and occasionally a
-- real 'Q4' when a filer bothers to submit one. It is an internal helper,
-- not agent-visible (no GRANT below). Most filers don't submit a standalone
-- Q4 10-Q, so summing raw rows directly (as the old single-view version did)
-- silently mixes a full annual total in with quarterly figures. quarterly_
-- metrics below resolves that before the agent ever sees a row.
CREATE VIEW _raw_period_facts AS
SELECT
    c.ticker,
    c.name,
    c.sector_label,
    cf.fiscal_year,
    cf.fiscal_period,
    cf.period_end,
    cf.form,
    MAX(cf.value) FILTER (WHERE cf.concept = 'revenue')                    AS revenue,
    MAX(cf.value) FILTER (WHERE cf.concept = 'cost_of_revenue')            AS cost_of_revenue,
    MAX(cf.value) FILTER (WHERE cf.concept = 'gross_profit')               AS gross_profit_reported,
    MAX(cf.value) FILTER (WHERE cf.concept = 'inventory')                  AS inventory,
    MAX(cf.value) FILTER (WHERE cf.concept = 'sga_expense')                AS sga_expense,
    MAX(cf.value) FILTER (WHERE cf.concept = 'operating_income')           AS operating_income,
    MAX(cf.value) FILTER (WHERE cf.concept = 'net_income')                 AS net_income,
    MAX(cf.value) FILTER (WHERE cf.concept = 'total_assets')               AS total_assets,
    MAX(cf.value) FILTER (WHERE cf.concept = 'total_current_assets')       AS total_current_assets,
    MAX(cf.value) FILTER (WHERE cf.concept = 'total_current_liabilities')  AS total_current_liabilities,
    MAX(cf.value) FILTER (WHERE cf.concept = 'cash_and_equivalents')       AS cash_and_equivalents,
    MAX(cf.value) FILTER (WHERE cf.concept = 'accounts_receivable')        AS accounts_receivable,
    -- Longest reported duration among this row's flow (duration) facts, in
    -- days. Some filers (e.g. TTWO) disclose a "selected quarterly
    -- financial data" table inside the 10-K itself, where each individual
    -- quarter's flow figures get tagged fiscal_period = 'FY' (fp identifies
    -- which filing disclosed the fact, not what period it covers), either
    -- alongside or instead of a genuine ~365-day annual total. Used below
    -- to stop quarterly_metrics from mistaking a ~90-day fragment tagged
    -- 'FY' for the real annual total.
    MAX(cf.period_end - cf.period_start) AS duration_days
FROM _canonical_facts cf
JOIN companies c ON c.cik = cf.cik
WHERE cf.fiscal_period IN ('Q1', 'Q2', 'Q3', 'Q4', 'FY')
GROUP BY c.ticker, c.name, c.sector_label, cf.fiscal_year, cf.fiscal_period, cf.period_end, cf.form;

-- Quarterly rows only (Q1-Q4), one row per (company, fiscal_year, quarter).
-- The standalone 'FY' row is never exposed directly. For flow metrics
-- (revenue, cost_of_revenue, sga_expense, operating_income, net_income) it
-- is only used to derive Q4 = FY - (Q1+Q2+Q3) when a real Q4 wasn't filed,
-- since summing FY alongside Q1-Q3 would double count a trailing-4-quarter
-- window. Balance-sheet / instant metrics (inventory, total_assets, etc.)
-- don't have this problem: the FY-tagged balance IS the fiscal-year-end
-- (i.e. Q4-end) snapshot, so derived Q4 rows use it directly.
CREATE VIEW quarterly_metrics AS
WITH fy_totals AS (
    -- Flow (duration) figures only count as "the annual total" when they
    -- actually span close to a year. Otherwise (see the duration_days
    -- comment above) they're a same-filing quarterly fragment mislabeled
    -- 'FY', and subtracting Q1+Q2+Q3 from one would produce nonsense (e.g.
    -- a negative derived Q4). Null them out rather than trusting them; the
    -- instant/balance-sheet columns are unaffected, since a balance IS the
    -- FY-end snapshot regardless of which duration facts share its row.
    SELECT ticker, name, sector_label, fiscal_year, period_end,
           CASE WHEN duration_days >= 330 THEN revenue END               AS revenue,
           CASE WHEN duration_days >= 330 THEN cost_of_revenue END       AS cost_of_revenue,
           CASE WHEN duration_days >= 330 THEN gross_profit_reported END AS gross_profit_reported,
           inventory,
           CASE WHEN duration_days >= 330 THEN sga_expense END           AS sga_expense,
           CASE WHEN duration_days >= 330 THEN operating_income END      AS operating_income,
           CASE WHEN duration_days >= 330 THEN net_income END            AS net_income,
           total_assets, total_current_assets,
           total_current_liabilities, cash_and_equivalents, accounts_receivable
    FROM _raw_period_facts
    WHERE fiscal_period = 'FY'
),
q123_sums AS (
    SELECT ticker, fiscal_year,
           SUM(revenue)                AS revenue,
           SUM(cost_of_revenue)        AS cost_of_revenue,
           SUM(gross_profit_reported)  AS gross_profit_reported,
           SUM(sga_expense)            AS sga_expense,
           SUM(operating_income)       AS operating_income,
           SUM(net_income)             AS net_income,
           COUNT(*)                    AS q_count
    FROM _raw_period_facts
    WHERE fiscal_period IN ('Q1', 'Q2', 'Q3')
    GROUP BY ticker, fiscal_year
),
reported_q4 AS (
    SELECT ticker, name, sector_label, fiscal_year, fiscal_period, period_end, form,
           revenue, cost_of_revenue, gross_profit_reported, inventory, sga_expense,
           operating_income, net_income, total_assets, total_current_assets,
           total_current_liabilities, cash_and_equivalents, accounts_receivable,
           FALSE AS is_derived
    FROM _raw_period_facts
    WHERE fiscal_period = 'Q4'
),
derived_q4 AS (
    SELECT
        fy.ticker, fy.name, fy.sector_label, fy.fiscal_year,
        'Q4'::text AS fiscal_period,
        fy.period_end,
        'FY-derived'::text AS form,
        -- Revenue and cost of revenue can never legitimately be negative.
        -- A negative result here means the FY and Q1-Q3 figures being
        -- subtracted don't actually describe the same underlying line item
        -- (e.g. a filer changed which XBRL tag maps to this concept
        -- mid-year, so the "annual total" and the quarterly figures aren't
        -- comparable even though both map to our canonical concept name;
        -- found via TTWO, which reclassified cost of revenue components
        -- more than once). Null it out rather than exposing a nonsense
        -- inventory-turnover figure.
        CASE WHEN fy.revenue - q.revenue >= 0
             THEN fy.revenue - q.revenue END               AS revenue,
        CASE WHEN fy.cost_of_revenue - q.cost_of_revenue >= 0
             THEN fy.cost_of_revenue - q.cost_of_revenue END AS cost_of_revenue,
        fy.gross_profit_reported - q.gross_profit_reported  AS gross_profit_reported,
        fy.inventory                                        AS inventory,
        fy.sga_expense           - q.sga_expense            AS sga_expense,
        fy.operating_income      - q.operating_income       AS operating_income,
        fy.net_income            - q.net_income             AS net_income,
        fy.total_assets                                     AS total_assets,
        fy.total_current_assets                             AS total_current_assets,
        fy.total_current_liabilities                        AS total_current_liabilities,
        fy.cash_and_equivalents                             AS cash_and_equivalents,
        fy.accounts_receivable                              AS accounts_receivable,
        TRUE AS is_derived
    FROM fy_totals fy
    JOIN q123_sums q ON q.ticker = fy.ticker AND q.fiscal_year = fy.fiscal_year
    -- only derive Q4 when we actually have all three quarters to subtract,
    -- and only when a real Q4 wasn't separately filed.
    WHERE q.q_count = 3
      AND NOT EXISTS (
          SELECT 1 FROM reported_q4 rq
          WHERE rq.ticker = fy.ticker AND rq.fiscal_year = fy.fiscal_year
      )
)
SELECT ticker, name, sector_label, fiscal_year, fiscal_period, period_end, form,
       revenue, cost_of_revenue, gross_profit_reported, inventory, sga_expense,
       operating_income, net_income, total_assets, total_current_assets,
       total_current_liabilities, cash_and_equivalents, accounts_receivable,
       FALSE AS is_derived
FROM _raw_period_facts
WHERE fiscal_period IN ('Q1', 'Q2', 'Q3')

UNION ALL
SELECT * FROM reported_q4

UNION ALL
SELECT * FROM derived_q4;

-- Derived ratios. Gross profit falls back to (revenue - cost_of_revenue)
-- when a company doesn't report GrossProfit as its own XBRL tag.
-- Inventory turnover and DIO use trailing-4-quarter COGS over the latest
-- inventory balance, a standard approximation when we don't have
-- beginning-of-period inventory for a true average. Because quarterly_
-- metrics above already resolved Q4 (derived or reported), this window is
-- now guaranteed to sum exactly four real quarters, never a quarter
-- double-counted against an annual total.
CREATE VIEW derived_metrics AS
WITH base AS (
    SELECT
        *,
        COALESCE(gross_profit_reported, revenue - cost_of_revenue) AS gross_profit,
        LAG(revenue, 4) OVER (PARTITION BY ticker ORDER BY period_end) AS revenue_yoy_ago,
        LAG(revenue, 1) OVER (PARTITION BY ticker ORDER BY period_end) AS revenue_prev_q,
        SUM(cost_of_revenue) OVER (
            PARTITION BY ticker ORDER BY period_end
            ROWS BETWEEN 3 PRECEDING AND CURRENT ROW
        ) AS cost_of_revenue_ttm
    FROM quarterly_metrics
)
SELECT
    ticker,
    name,
    sector_label,
    fiscal_year,
    fiscal_period,
    period_end,
    is_derived,
    revenue,
    cost_of_revenue,
    gross_profit,
    ROUND(100.0 * gross_profit / NULLIF(revenue, 0), 2)                     AS gross_margin_pct,
    inventory,
    cost_of_revenue_ttm,
    ROUND(cost_of_revenue_ttm / NULLIF(inventory, 0), 2)                    AS inventory_turnover_ttm,
    ROUND(365.0 * inventory / NULLIF(cost_of_revenue_ttm, 0), 1)            AS days_inventory_outstanding,
    ROUND(100.0 * (revenue - revenue_yoy_ago) / NULLIF(revenue_yoy_ago, 0), 2) AS revenue_yoy_growth_pct,
    ROUND(100.0 * (revenue - revenue_prev_q) / NULLIF(revenue_prev_q, 0), 2)   AS revenue_qoq_growth_pct,
    ROUND(100.0 * operating_income / NULLIF(revenue, 0), 2)                 AS operating_margin_pct,
    ROUND(100.0 * net_income / NULLIF(revenue, 0), 2)                       AS net_margin_pct,
    ROUND(total_current_assets / NULLIF(total_current_liabilities, 0), 2)   AS current_ratio
FROM base;

-- The agent's DB role only ever gets SELECT on these two views. Never on
-- the raw tables, never on _raw_period_facts, never INSERT/UPDATE/DELETE
-- anywhere. See src/agent/guardrails.py for the second layer of defense
-- (query validation) on top of this DB-level one.
GRANT SELECT ON quarterly_metrics TO sports_intel_readonly;
GRANT SELECT ON derived_metrics TO sports_intel_readonly;
