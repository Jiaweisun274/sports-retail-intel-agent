-- Raw storage layer for SEC EDGAR XBRL company facts.
-- Design note: we store facts close to how EDGAR reports them (one row per
-- reported fact) rather than pre-pivoting into a wide table. Company filers
-- are inconsistent about which XBRL tag they use for the same underlying
-- concept (e.g. some report "Revenues", others switch to
-- "RevenueFromContractWithCustomerExcludingAssessedTax" after ASC 606
-- adoption). We resolve that inconsistency once, in the ETL layer, by
-- writing a canonical `concept` label alongside the raw `tag`. See
-- src/etl/concept_map.py. Downstream SQL then only ever queries `concept`,
-- never the raw XBRL tag.

CREATE TABLE IF NOT EXISTS companies (
    cik             TEXT PRIMARY KEY,          -- SEC CIK, zero-padded to 10 digits
    ticker          TEXT UNIQUE NOT NULL,
    name            TEXT NOT NULL,
    sic             TEXT,                      -- Standard Industrial Classification code
    sic_description TEXT,
    sector_label    TEXT,                      -- our own grouping: 'apparel' / 'gaming'
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS financial_facts (
    id            BIGSERIAL PRIMARY KEY,
    cik           TEXT NOT NULL REFERENCES companies(cik) ON DELETE CASCADE,
    taxonomy      TEXT NOT NULL,               -- e.g. 'us-gaap'
    tag           TEXT NOT NULL,               -- raw XBRL tag as reported, e.g. 'InventoryNet'
    concept       TEXT,                        -- canonical concept, e.g. 'inventory' (nullable: unmapped tags are still kept)
    unit          TEXT NOT NULL,               -- e.g. 'USD'
    period_start  DATE,                        -- null for instant (point-in-time) facts like balance-sheet items
    period_end    DATE NOT NULL,
    fiscal_year   INTEGER NOT NULL,
    fiscal_period TEXT NOT NULL,                -- 'Q1','Q2','Q3','Q4','FY'
    form          TEXT NOT NULL,                -- '10-Q' / '10-K'
    filed_date    DATE NOT NULL,
    value         NUMERIC NOT NULL,
    frame         TEXT,                         -- EDGAR "frame" identifier, useful for cross-company period alignment
    UNIQUE (cik, tag, unit, period_end, fiscal_period, form, filed_date)
);

CREATE INDEX IF NOT EXISTS idx_financial_facts_concept ON financial_facts (concept);
CREATE INDEX IF NOT EXISTS idx_financial_facts_cik_period ON financial_facts (cik, period_end);
CREATE INDEX IF NOT EXISTS idx_financial_facts_fiscal ON financial_facts (cik, fiscal_year, fiscal_period);

-- App-facing role: the agent connects as this role, which only ever gets
-- SELECT on views (see src/transform/metrics_views.sql). It has no access
-- to raw tables or write privileges. Created here so schema + guardrail
-- setup live in one reviewable file.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sports_intel_readonly') THEN
        CREATE ROLE sports_intel_readonly WITH LOGIN PASSWORD 'devpassword_readonly';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE sports_retail_intel TO sports_intel_readonly;
GRANT USAGE ON SCHEMA public TO sports_intel_readonly;
