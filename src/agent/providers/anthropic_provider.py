"""Claude tool-use loop. See src/agent/agent.py for the provider dispatcher --
this file and openai_provider.py deliberately expose the exact same
signature (`ask(question, model=None) -> AgentResult`) so nothing else in
the codebase (Streamlit app, anomaly scan, tests) has to know or care which
one actually ran."""

from __future__ import annotations

import json
import os

import anthropic

from src.agent.tools import TOOL_DEFINITIONS, TOOL_IMPLEMENTATIONS
from src.agent.types import MAX_TOOL_ITERATIONS, SYSTEM_PROMPT, AgentResult, ToolCallTrace


def ask(question: str, model: str | None = None) -> AgentResult:
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    model = model or os.environ.get("AGENT_MODEL", "claude-sonnet-4-5")

    messages = [{"role": "user", "content": question}]
    trace: list[ToolCallTrace] = []

    for _ in range(MAX_TOOL_ITERATIONS):
        response = client.messages.create(
            model=model,
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            tools=TOOL_DEFINITIONS,
            messages=messages,
        )

        if response.stop_reason != "tool_use":
            final_text = "".join(
                block.text for block in response.content if block.type == "text"
            )
            return AgentResult(answer=final_text, trace=trace, raw_messages=messages)

        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            impl = TOOL_IMPLEMENTATIONS.get(block.name)
            output = impl(**block.input) if impl else {"error": f"Unknown tool: {block.name}"}
            trace.append(ToolCallTrace(tool_name=block.name, tool_input=block.input, tool_output=output))
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": json.dumps(output, default=str),
            })

        messages.append({"role": "user", "content": tool_results})

    return AgentResult(
        answer="I couldn't reach a confident answer within the tool-call budget for this question.",
        trace=trace,
        raw_messages=messages,
    )
