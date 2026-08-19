"""
Confirms the LLM_PROVIDER dispatcher in src/agent/agent.py routes to the
right backend and rejects garbage, without making a real API call to
either provider (both providers' ask() are mocked out).
"""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent import agent
from src.agent.types import AgentResult


def main():
    with patch("src.agent.providers.anthropic_provider.ask", return_value=AgentResult(answer="from-anthropic")):
        result = agent.ask("q", provider="anthropic")
        assert result.answer == "from-anthropic", result.answer
    print("anthropic dispatch OK")

    with patch("src.agent.providers.openai_provider.ask", return_value=AgentResult(answer="from-openai")):
        result = agent.ask("q", provider="openai")
        assert result.answer == "from-openai", result.answer
    print("openai dispatch OK")

    try:
        agent.ask("q", provider="bogus")
        raise AssertionError("expected ValueError for unknown provider")
    except ValueError:
        print("unknown-provider rejection OK")

    print("\nAll provider-dispatch checks passed.")


if __name__ == "__main__":
    main()
