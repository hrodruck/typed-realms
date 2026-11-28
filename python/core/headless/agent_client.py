"""
Agent Client abstraction for the LLM Agent Tester.

This allows the AgentTester to be driven by different "brains":
- Local LLM (future)
- Remote HTTP endpoint (for Grok Build, Claude Code, custom agents, etc.)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List
import httpx


class BaseAgentClient(ABC):
    """
    Abstract interface for anything that can decide the next player action
    for the Agent Tester.
    """

    @abstractmethod
    async def decide_next_action(
        self,
        current_state: Dict[str, Any],
        last_simulator_prompt: str,
        last_simulator_response: str,
        goals: List[str],
        transcript: List[Dict[str, Any]],
        current_goal_index: int = 0,
    ) -> Dict[str, Any]:
        """
        Given rich context, return the next decision.

        Expected return format:
        {
            "command": "string the player should type",
            "reasoning": "explanation of why this action",
            "issues": ["list of problems/inconsistencies observed"],
            "goal_progress": "optional note about which goals are being worked on",
            "goal_index": 0,   // proposal/declaration: 0-based index. The harness (AgentTester or grok file runner) enforces strictly one-at-a-time (+0 stay or +1 only). Provide full goals list + history so the brain can judge when to step.
            "advance_goal": false  // legacy boolean; use goal_index instead for robustness
        }
        """
        pass

    async def close(self):
        """Optional cleanup."""
        pass


class HttpAgentClient(BaseAgentClient):
    """
    Talks to a remote agent (e.g. running in Grok Build, Claude Code, or a custom server)
    via HTTP POST.

    The remote agent receives a rich JSON payload and must return a decision JSON.
    """

    def __init__(self, endpoint: str, timeout: float = 120.0):
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self._client = httpx.AsyncClient(timeout=timeout)

    async def decide_next_action(
        self,
        current_state: Dict[str, Any],
        last_simulator_prompt: str,
        last_simulator_response: str,
        goals: List[str],
        transcript: List[Dict[str, Any]],
        current_goal_index: int = 0,
    ) -> Dict[str, Any]:
        payload = {
            "current_state": current_state,
            "last_simulator_prompt": last_simulator_prompt,
            "last_simulator_response": last_simulator_response,
            "goals": goals,
            "current_goal_index": current_goal_index,
            "transcript": transcript[-5:],  # last 5 turns to keep context reasonable
        }

        try:
            resp = await self._client.post(
                f"{self.endpoint}/decide",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            return data
        except Exception as e:
            print(f"[HttpAgentClient] Error calling agent endpoint: {e}")
            return {
                "command": "wait",
                "reasoning": f"Failed to contact agent endpoint: {e}",
                "issues": ["Agent endpoint unreachable"],
            }

    async def close(self):
        await self._client.aclose()


# Placeholder for future local LLM-based agent (e.g. using MercuryClient or another local model)
class LocalLLMAgentClient(BaseAgentClient):
    """
    NOT YET IMPLEMENTED.

    This would be an agent that runs entirely locally using an LLM client
    (e.g. MercuryClient or another model) without needing an external HTTP server.

    When implemented, it will look something like:

        def __init__(self, llm_client: BaseLLMClient, ...):
            ...

    For now it raises NotImplementedError.
    """

    def __init__(self, *args, **kwargs):
        raise NotImplementedError(
            "LocalLLMAgentClient is not implemented yet. "
            "Use HttpAgentClient with --agent-endpoint for now, "
            "or implement this class if you want fully local LLM agent behavior."
        )

    async def decide_next_action(self, *args, **kwargs):
        raise NotImplementedError("LocalLLMAgentClient is not implemented.")
