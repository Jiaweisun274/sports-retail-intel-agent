"""OpenAI tool-calling loop. Same shape as anthropic_provider.py, same
public signature (`ask(question, model=None) -> AgentResult`), same
TOOL_DEFINITIONS/TOOL_IMPLEMENTATIONS from src.agent.tools. Only the
request/response wire format differs (OpenAI's Chat Completions "tools"
schema vs Anthropic's "tools" schema, and how each returns/expects tool
results), which is exactly what's isolated in this file."""

from __future__ import annotations

import json
import os

from openai import OpenAI

from src.agent.tools import TOOL_DEFINITIONS, TOOL_IMPLEMENTATIONS
from src.agent.types import MAX_TOOL_ITERATIONS, SYSTEM_PROMPT, AgentResult, ToolCallTrace


def _to_openai_tools(tool_defs: list[dict]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in tool_defs
    ]


def ask(question: str, model: str | None = None) -> AgentResult:
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    model = model or os.environ.get("OPENAI_AGENT_MODEL", "gpt-4o-mini")
    tools = _to_openai_tools(TOOL_DEFINITIONS)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    trace: list[ToolCallTrace] = []

    for _ in range(MAX_TOOL_ITERATIONS):
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )
        msg = response.choices[0].message

        if not msg.tool_calls:
            return AgentResult(answer=msg.content or "", trace=trace, raw_messages=messages)

        messages.append({
            "role": "assistant",
            "content": msg.content,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ],
        })

        for tc in msg.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError as e:
                output = {"error": f"Model produced invalid JSON arguments: {e}"}
                args = {}
            else:
                impl = TOOL_IMPLEMENTATIONS.get(name)
                output = impl(**args) if impl else {"error": f"Unknown tool: {name}"}

            trace.append(ToolCallTrace(tool_name=name, tool_input=args, tool_output=output))
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(output, default=str),
            })

    return AgentResult(
        answer="I couldn't reach a confident answer within the tool-call budget for this question.",
        trace=trace,
        raw_messages=messages,
    )
