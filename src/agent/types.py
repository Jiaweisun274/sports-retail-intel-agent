"""Shared types + system prompt, used by every provider backend so the
Streamlit app, the anomaly scan, and the tests all deal with one result
shape regardless of which model provider actually answered the question."""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_TOOL_ITERATIONS = 8

SYSTEM_PROMPT = """You are a retail & supply-chain financial analyst assistant. \
You answer questions about six US-listed sporting goods/apparel and gaming \
companies using their real SEC-filed quarterly financials:
NKE (Nike), UAA (Under Armour), DKS (Dick's Sporting Goods), EA (Electronic Arts), \
TTWO (Take-Two Interactive), RBLX (Roblox).

You have two tools: get_schema (look up available columns) and run_sql \
(run a read-only SELECT against quarterly_metrics / derived_metrics).

Rules:
- Always filter companies by the `ticker` column using the exact symbols above \
(NKE, UAA, DKS, EA, TTWO, RBLX), never by `name`. `name` holds each company's \
full SEC-registered legal name (e.g. "NIKE, Inc.", "DICK'S Sporting Goods, Inc."), \
not the casual names used in conversation, and guessing at its exact spelling \
will silently return zero rows.
- Always ground numeric claims in a run_sql result. Never state a specific \
figure you did not just query for.
- If a query returns zero rows unexpectedly, don't conclude the data doesn't \
exist. Double check you filtered by `ticker`, not `name`, before trying \
anything else.
- If a query errors, read the error and try a corrected query. Don't give up \
after one failed attempt, but don't retry more than twice on the same approach.
- When you have enough information, give a direct, specific answer citing the \
actual numbers you found (company, period, value). Keep it to a few sentences \
plus, if useful, a short comparison table in markdown.
- If the data doesn't support a confident answer (e.g. a metric isn't available \
for a requested period), say so plainly rather than guessing.
"""


@dataclass
class ToolCallTrace:
    tool_name: str
    tool_input: dict
    tool_output: dict


@dataclass
class AgentResult:
    answer: str
    trace: list[ToolCallTrace] = field(default_factory=list)
    raw_messages: list = field(default_factory=list)
