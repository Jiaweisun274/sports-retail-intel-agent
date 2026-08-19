"""
Streamlit chat UI: ask a business question in plain English, see the
agent's answer plus its full reasoning trace (every tool call, the exact
SQL it ran, and the raw result) so the "agentic" part is actually visible,
not just claimed.

Run with: streamlit run src/app/app.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
load_dotenv()

from src.agent.agent import ask
from src.etl.companies import COMPANY_UNIVERSE


def _maybe_chart(df: pd.DataFrame) -> None:
    """Best-effort: if there's an obvious time/period column and at least one
    other numeric column, draw a quick line chart. Silently skips otherwise
    -- this is a nice-to-have, not something worth being clever about."""
    period_cols = [c for c in df.columns if "period" in c.lower() or c.lower() == "fiscal_year"]
    numeric_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and c not in period_cols]
    if period_cols and numeric_cols:
        try:
            chart_df = df.set_index(period_cols[0])[numeric_cols]
            st.line_chart(chart_df)
        except Exception:
            pass  # charting is a bonus, never worth crashing the page over


def render_trace(trace_dicts: list[dict]) -> None:
    if not trace_dicts:
        return
    with st.expander(f"Reasoning trace ({len(trace_dicts)} tool call(s))"):
        for i, step in enumerate(trace_dicts, start=1):
            st.markdown(f"**Step {i}: `{step['tool_name']}`**")
            if step["tool_name"] == "run_sql":
                st.code(step["tool_input"].get("query", ""), language="sql")
            else:
                st.json(step["tool_input"])
            output = step["tool_output"]
            if isinstance(output, dict) and "rows" in output and "columns" in output:
                if output["rows"]:
                    df = pd.DataFrame(output["rows"], columns=output["columns"])
                    st.dataframe(df, use_container_width=True)
                    _maybe_chart(df)
                else:
                    st.caption("(query returned 0 rows)")
            elif isinstance(output, dict) and "error" in output:
                st.error(output["error"])
            else:
                st.json(output)


st.set_page_config(page_title="Sports & Gaming Retail Intelligence Agent", layout="wide")

with st.sidebar:
    st.header("About this agent")
    st.markdown(
        "Ask a retail / supply-chain / pricing question about six US-listed "
        "sporting goods and gaming companies. The agent inspects a real "
        "Postgres schema, writes and runs read-only SQL against real SEC "
        "filings data, and shows its work."
    )
    st.subheader("Company universe")
    for c in COMPANY_UNIVERSE:
        st.markdown(f"- **{c['ticker']}** ({c['sector_label']})")
    st.subheader("Data source")
    st.markdown(
        "SEC EDGAR XBRL company facts (public, free, no license restrictions). "
        "See the README for why this project deliberately doesn't use a "
        "paid/licensed financial data provider."
    )
    st.subheader("Guardrails")
    st.markdown(
        "- Agent DB role has SELECT only, on 2 derived views, nothing else\n"
        "- App-layer validator rejects anything but a single SELECT/WITH\n"
        "- Every query runs in a read-only transaction with a 5s timeout"
    )
    st.markdown("[README](../README.md) · [Engineering deep dive](../docs/ENGINEERING.md)")

st.title("Sports & Gaming Retail Intelligence Agent")
st.caption(
    "Example: \"Which apparel company improved inventory turnover the most "
    "over the last 8 quarters, and did gross margin follow?\""
)

if "messages" not in st.session_state:
    st.session_state.messages = []  # list of {role, content, trace}

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        render_trace(msg.get("trace") or [])

question = st.chat_input("Ask a question about these companies' financials...")
if question:
    st.session_state.messages.append({"role": "user", "content": question, "trace": None})
    with st.chat_message("user"):
        st.markdown(question)

    with st.chat_message("assistant"):
        with st.spinner("Investigating..."):
            result = ask(question)
        st.markdown(result.answer)
        trace_dicts = [
            {"tool_name": t.tool_name, "tool_input": t.tool_input, "tool_output": t.tool_output}
            for t in result.trace
        ]
        render_trace(trace_dicts)

    st.session_state.messages.append(
        {"role": "assistant", "content": result.answer, "trace": trace_dicts}
    )
