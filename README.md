# Sports & Gaming Retail Intelligence Agent

**Ask a business question in plain English. Get a real answer, backed by real financial data, with the reasoning shown.**

*[See it in action below](#see-it-in-action) · [Engineering deep dive](docs/ENGINEERING.md) · [中文](README.zh-CN.md)*

## What this is

An AI agent that answers retail, supply chain, and pricing questions about
six public sporting goods and gaming companies. These are the kind of
questions a retail analyst, category manager, or investor relations team
asks every quarter, and the agent answers them by querying real SEC-filed
financial data and explaining its reasoning as it goes. A second, scheduled
version of the same agent runs on its own every week, checks the newest
quarterly filings for anything statistically unusual, and writes a short
memo flagging it without anyone asking.

It touches a few different areas at once: the business side (inventory
efficiency, margin trends, pricing power, the kind of thing a retail
analyst actually cares about), a real SQL layer against a real database and an agent with working guardrails rather than
a thin wrapper around a chat API.

## See it in action

![Demo: asking the agent a real question and getting a data-grounded answer with a visible reasoning trace](docs/assets/demo.gif)

> **You ask:** "Which apparel company improved inventory turnover the most over the last 8 quarters, and did gross margin follow?"
>
> **The agent:** looks up the schema, queries `derived_metrics` for Nike, Under Armour, and Dick's Sporting Goods, and answers. Under Armour posted the biggest improvement: inventory turnover rose from 1.71x to 2.37x over the period, and gross margin rose alongside it too (44.42% to 54.09%). Nike's turnover stayed roughly flat around 3.5x to 3.7x, still the highest of the three but without much movement, and Dick's improved a little as well. Turnover and gross margin moved together for Under Armour in this run, though that won't always be the case.

This is a real run against live SEC data, not a scripted demo. The full
question, SQL, and answer are in the
[engineering deep dive](docs/ENGINEERING.md#a-real-question-end-to-end).
Showing that work is deliberate: every answer comes with an expandable
trace of exactly what it looked up and how, because a business tool nobody
can audit isn't one most companies would actually trust.

## Where this fits in the analytics workflow

![Diagram comparing the traditional analytics workflow, where an analyst manually writes SQL for each new business question, against this project's workflow, where an agent writes that SQL instead, while the same human-built semantic layer underneath stays unchanged in both](docs/assets/workflow-comparison.svg)

The semantic layer stays the same either way: the actual definitions of
gross margin, inventory turnover, and every other metric, plus all the real
SEC data-quality fixes documented in the
[engineering doc](docs/ENGINEERING.md), are human-written and tested, the
same as they'd be in a traditional analytics setup. What the agent changes
is the ad hoc layer. A stakeholder's one-off question would normally sit in
an analyst's queue waiting for a hand-written query; here the agent writes
that specific query itself in seconds, reading only from the pre-vetted
views. It has no way to define what a metric means, only to ask an
already-trusted one a new question.

## Companies covered

| Company | Ticker | Why it's in scope |
|---|---|---|
| Nike | NKE | Largest pure-play apparel/footwear brand |
| Under Armour | UAA | Smaller apparel brand, useful contrast to Nike's scale |
| Dick's Sporting Goods | DKS | A retailer, not a brand, so different inventory dynamics |
| Electronic Arts | EA | Gaming publisher |
| Take-Two Interactive | TTWO | Gaming publisher |
| Roblox | RBLX | Gaming platform, different business model again |

## A few details worth knowing

- **The data layer**: financial data lives in Postgres, queried live with joins, window functions, and derived metrics, rather than a CSV loaded into pandas once.
- **How the agent behaves**: it decides what to look up and in what order rather than following a fixed script, and it self-corrects when a query comes back with an error instead of giving up.
- **Guardrails**: the agent can only run read-only queries against two curated views. That's enforced three separate ways (database permissions, transaction limits, and query validation), since a system prompt alone isn't much of a safeguard.
- **Switching model providers**: the agent runs on either Claude or OpenAI depending on a single config line, with no changes needed to the guardrails, the data layer, or the UI.
- **The scheduled job**: it independently reviews new data every week and drafts its own findings, not just answering questions when asked. See `docs/watch_memos/` once it's run a few cycles.

## Try it yourself

The interface is a small Streamlit chat app (`src/app/app.py`). Ask a
question, get an answer plus the expandable reasoning trace shown above.
Once the database is set up and `.env` is configured (see the
[engineering deep dive](docs/ENGINEERING.md#running-this-yourself) for the
full walkthrough covering Postgres, the SEC data pull, and API keys):

```bash
streamlit run src/app/app.py
```

Full setup instructions, architecture, and the guardrail design are in the
[engineering deep dive](docs/ENGINEERING.md) for anyone who wants the
technical detail.
