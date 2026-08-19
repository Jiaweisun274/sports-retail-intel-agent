"""
Canonical concept -> raw XBRL tag mapping.

SEC filers are not consistent about which us-gaap tag they use for the same
underlying line item. The most common source of this is the ASC 606 revenue
recognition standard adopted around 2018, which caused most companies to
switch from `Revenues` to `RevenueFromContractWithCustomerExcludingAssessedTax`.
Older filings (pre-2018) and some smaller filers still use the legacy tags.

Each concept maps to an ordered list of acceptable tags, highest priority
first. During load, for a given (company, period), we take the first tag in
the list that has a reported value and record it under the canonical
`concept` name. If a company reports more than one matching tag for the same
period (rare, but happens during transition years), the higher-priority tag
wins and the other is still stored (concept left null) for auditability.
"""

from __future__ import annotations

TAXONOMY = "us-gaap"

CONCEPT_MAP: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ],
    "cost_of_revenue": [
        "CostOfGoodsAndServicesSold",
        "CostOfRevenue",
        "CostOfGoodsSold",
    ],
    "gross_profit": [
        "GrossProfit",
    ],
    "inventory": [
        "InventoryNet",
        # Companies with little/no raw-material or work-in-process inventory
        # (Nike outsources manufacturing, so its balance sheet inventory is
        # effectively all finished goods) sometimes tag the headline balance
        # sheet figure this way instead of the generic InventoryNet. Found
        # by diagnosing why Nike's inventory data silently stopped after
        # 2011 in a real ETL run. InventoryNet is what Nike used through
        # 2011, then it switched to this tag.
        "InventoryFinishedGoodsNetOfReserves",
    ],
    "sga_expense": [
        "SellingGeneralAndAdministrativeExpense",
    ],
    "operating_income": [
        "OperatingIncomeLoss",
    ],
    "net_income": [
        "NetIncomeLoss",
        "ProfitLoss",
    ],
    "total_assets": [
        "Assets",
    ],
    "total_current_assets": [
        "AssetsCurrent",
    ],
    "total_current_liabilities": [
        "LiabilitiesCurrent",
    ],
    "cash_and_equivalents": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ],
    "accounts_receivable": [
        "AccountsReceivableNetCurrent",
    ],
}

# Reverse index: raw tag -> canonical concept (first mapping wins if a tag
# were ever listed under two concepts, which should not happen).
TAG_TO_CONCEPT: dict[str, str] = {}
for _concept, _tags in CONCEPT_MAP.items():
    for _tag in _tags:
        TAG_TO_CONCEPT.setdefault(_tag, _concept)


def concept_for_tag(tag: str) -> str | None:
    return TAG_TO_CONCEPT.get(tag)


def all_mapped_tags() -> set[str]:
    return set(TAG_TO_CONCEPT.keys())