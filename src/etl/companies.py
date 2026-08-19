"""Company universe for this project: US-listed sporting goods/apparel and
gaming companies, chosen deliberately as EDGAR filers (so we get clean XBRL
data with no licensing questions attached) and as companies whose supply
chain / inventory / pricing dynamics are genuinely interesting to compare.

Each entry may include an explicit "cik" override. SEC's
company_tickers.json (used by default to resolve ticker -> CIK) is
convenient but not exhaustive. Electronic Arts, despite being a large,
long-listed filer, simply isn't in it, confirmed by searching that file by
company name as well as ticker and coming up empty. When an override is
present, src/etl/load_to_postgres.py uses it directly and skips the live
lookup for that ticker; otherwise it falls back to the ticker file as usual.
"""

COMPANY_UNIVERSE = [
    {"ticker": "NKE", "sector_label": "apparel"},   # Nike
    {"ticker": "UAA", "sector_label": "apparel"},   # Under Armour (Class A)
    {"ticker": "DKS", "sector_label": "apparel"},   # Dick's Sporting Goods (retailer, not just a brand, good contrast)
    # EA is missing from SEC's company_tickers.json entirely (not a casing/
    # whitespace issue; confirmed absent by ticker and by company-name
    # search). CIK confirmed directly via SEC's company search
    # (browse-edgar?action=getcompany&company=electronic+arts): CIK
    # 0000712515, "ELECTRONIC ARTS INC.", Redwood City CA. Matches.
    {"ticker": "EA", "sector_label": "gaming", "cik": "0000712515"},
    {"ticker": "TTWO", "sector_label": "gaming"},   # Take-Two Interactive
    {"ticker": "RBLX", "sector_label": "gaming"},   # Roblox
]