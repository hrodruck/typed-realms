"""
APILLMClient

A thin BaseAgentClient that drives decisions by calling a powerful external
LLM via its API (OpenAI-compatible or Anthropic style).

Designed for the new "AI Player" harness:
- The model is given the full goals list + the full last ~5 turns of objective history
  (commands + game outcomes/views + harness-accepted gi anchors). It is also told the
  harness's current firm one-at-a-time goal pointer.
- The model returns a structured decision (with goal_index proposal for observability,
  reporting, and to signal when it judges the current goal complete) + optional meta_action.
- The harness (AgentTester) strictly clamps advances to +0 or +1 per turn.
- Works with any provider the user configures (Grok, Claude, GPT, etc.).
- xAI/Grok calls use the API default reasoning tier (reasoning_effort is not sent).
- Easy to run many independent instances in parallel (just launch N processes).
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import httpx

from .agent_client import BaseAgentClient


class APILLMClient(BaseAgentClient):
    """
    Client that asks an external powerful LLM (via API) for the next player
    command by sending the full goals list + objective history of the last 5
    turns from the transcript (commands taken + the resulting game outcomes /
    player views + the gi the *harness accepted* for that turn after +0/+1 clamp;
    the model's own prior free-text reasonings are omitted to avoid
    self-reinforcement of bad goal tracking).

    The model receives the harness's current firm one-at-a-time goal pointer
    explicitly, plus the clean objective history (gi anchors + concrete results)
    so it can re-assess. It returns a goal_index proposal; the harness (AgentTester)
    will only honor current or current+1. The returned goal_index is still recorded
    for logs, decisions, and metrics.

    The main narrative for the *current* decision remains the latest simulator
    response. Recent history turns are rendered more fully.
    """

    def __init__(
        self,
        provider: str = "openai",
        model: str = "gpt-4o-mini",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        temperature: float = 0.6,
        max_tokens: int = 350,
        timeout: float = 120.0,
    ):
        self.provider = provider.lower().strip()
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

        if api_key:
            self.api_key = api_key
        elif self.provider in ("openai", "grok", "xai"):
            self.api_key = os.getenv("OPENAI_API_KEY") or os.getenv("GROK_API_KEY") or os.getenv("XAI_API_KEY")
        elif self.provider == "anthropic":
            self.api_key = os.getenv("ANTHROPIC_API_KEY")
        else:
            self.api_key = None

        if not self.api_key:
            # We allow creation; the first call will surface a clear error.
            pass

        self.base_url = base_url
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
        """
        Build a prompt containing the full goals list + objective recent history
        of the last 5 turns (commands taken + resulting player views/outcomes +
        the gi the *harness accepted* for each of those turns after one-at-a-time
        enforcement; prior model reasoning texts omitted) plus the current observation.
        The model uses the clean history + explicit harness current to re-assess and
        returns a goal_index proposal (the harness will only ever advance +0 or +1).

        current_goal_index (the harness's firmly tracked one-at-a-time pointer) is now
        surfaced explicitly in the prompt so the model can return exactly that or +1.
        """
        if not self.api_key:
            return self._safe_fallback("No API key configured for APILLMClient")

        # The harness now surfaces its authoritative current_goal_index (enforced +0/+1
        # only). We still give the model the full goals list + recent objective history
        # (with harness-accepted gi anchors from prior turns) so it can re-assess progress
        # from concrete evidence, but its returned goal_index is treated as a proposal that
        # the harness (AgentTester) will clamp to at most one step forward.

        # Full goals list (0-based indices to be used in the goal_index field)
        if goals:
            goals_text = "\n".join(
                f"{i}: {g}" for i, g in enumerate(goals)
            )
        else:
            goals_text = "none"

        # The most useful "current turn" signal for the player brain is usually
        # the narrative the player just saw (the simulator response contains it).
        narrative = ""
        if isinstance(last_simulator_response, str) and last_simulator_response:
            # Try to pull a short "Player View" section if present, else whole thing.
            if "### Player View" in last_simulator_response:
                narrative = last_simulator_response.split("### Player View", 1)[1][:1500]
            else:
                narrative = last_simulator_response[:1200]

        state_hint = ""
        if isinstance(current_state, dict):
            cl = current_state.get("current_level", "unknown")
            ps = current_state.get("player_state", "")
            inv = current_state.get("inventory", current_state.get("Inventory", ""))
            objs = current_state.get("objects", [])
            state_hint = f"Current level: {cl}. Player: {ps}. Inventory: {inv}. Visible key objects: {objs[:8]}"

        # Objective recent history (last 5 turns: commands taken + observed results +
        # the gi the *harness accepted* after +0/+1 clamp on that prior turn). Past
        # free-text reasonings from the model are omitted to avoid re-anchoring on
        # previous (sometimes incorrect) goal assessments. The model uses the goals
        # list + explicit harness current + this clean action + gi + result history
        # to decide whether to stay on the current goal or propose +1.
        recent_history = self._format_recent_turns(transcript, k=5)

        # Compute a safe current label for the explicit anchor we show the model.
        current_goal_text = "none"
        if goals and 0 <= current_goal_index < len(goals):
            current_goal_text = f"{current_goal_index}: {goals[current_goal_index]}"

        prompt = f"""You are an expert player of Prompt Warrior (a roguelike whose state is updated by an LLM simulator).

Goals (pursue them in *strict sequential order, one at a time*; return the 0-based index in the goal_index field):
{goals_text}

Harness current goal (the runner's firm one-at-a-time pointer; only this goal or the immediate next may be returned):
{current_goal_text}

Recent turns (last up to 5: the actions previously taken and the actual game outcomes / views so you can assess progress toward the goals yourself; each line includes the goal_index (gi) the *harness accepted* for that turn after enforcing +0/+1 only, and any [LEVEL TRANSITION -> XXX] that occurred on that turn):
{recent_history or "(no prior turns)"}

Current situation (latest observation):
Narrative / what the player just experienced:
{narrative or "(no narrative this turn)"}

State summary for this turn:
{state_hint or "(no extra state)"}

(White-box optional) Last simulator response (raw excerpt):
{(last_simulator_response or "")[:800]}

Rules reminder (short):
- Give a natural English command the player should type (e.g. "move north toward the spiderweb exit", "drink from the fountain", "attack the goblin", "resist the voice and move south").
- Return a goal_index that is **either the harness current value above (this command continues the active goal) or exactly current+1** (only when the latest observation + history provide clear evidence the prior goal is complete and your command targets the next one). The runner/harness will never advance the active goal by more than one step per turn and will ignore attempts to skip ahead or regress.
- **Level transitions are important signals**: If a recent turn line shows "[LEVEL TRANSITION -> new_level]" (or new_level= in older history), and the current state summary shows a different "Current level", and the active/current harness goal was something like "Exit the room" or a movement-to-exit goal, treat that as strong evidence the exit goal has been completed. Advance the goal_index (to current or current+1) for your decision. The narrative from the new level will usually confirm you are in a different area.
- If the last simulator result looks inconsistent, broken, or clearly harmful, you can return meta_action: "recompute" together with the command you want to retry. The system will re-run the previous player action from backup state.

Output EXACTLY one JSON object and nothing else:
{{"command": "the exact command string", "reasoning": "one short sentence", "goal_index": <int or null>, "meta_action": null or "recompute"}}
"""

        try:
            if self.provider in ("openai", "grok", "xai"):
                data = await self._call_openai_compatible(prompt)
            elif self.provider == "anthropic":
                data = await self._call_anthropic(prompt)
            else:
                # Fallback to openai-compatible
                data = await self._call_openai_compatible(prompt)

            # The model is instructed to return the JSON as the message content.
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "") if self.provider != "anthropic" else data.get("content", [{}])[0].get("text", "")

            # Some providers wrap it; try to extract the first {...} block.
            if not content or "{" not in content:
                # Try the raw response if the wrapper was different
                content = str(data)[:2000]

            # Extract JSON object
            start = content.find("{")
            end = content.rfind("}") + 1
            if start != -1 and end > start:
                json_str = content[start:end]
                decision = json.loads(json_str)
            else:
                decision = json.loads(content)

            # Normalize to what the rest of the system expects
            cmd = str(decision.get("command") or decision.get("text") or "wait").strip()
            reasoning = str(decision.get("reasoning") or decision.get("reason") or "").strip()[:300]
            gidx = decision.get("goal_index")
            meta = decision.get("meta_action")

            result = {
                "command": cmd or "wait",
                "reasoning": reasoning,
            }
            # goal_index from the brain is a *proposal*. AgentTester (the harness) enforces
            # strictly one-at-a-time (+0 or +1 only). We parse it for logging/persistency
            # and it is still shown in history (the harness-accepted value after clamp).
            if gidx is not None:
                try:
                    result["goal_index"] = int(gidx)
                except Exception:
                    pass
            if meta:
                result["meta_action"] = str(meta)

            return result

        except Exception as e:
            # Never crash the whole run because of one LLM call.
            return self._safe_fallback(f"LLM call failed: {e}")

    async def _call_openai_compatible(self, prompt: str) -> dict:
        url = self.base_url or "https://api.openai.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.provider in ("grok", "xai"):
            # xAI/Grok often uses the same path but different base if user supplies it
            if not self.base_url:
                url = "https://api.x.ai/v1/chat/completions"

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "You are a precise JSON-only decision maker for a roguelike. Output only the requested JSON."},
                {"role": "user", "content": prompt},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},  # helps when supported
        }
        # Intentionally omit reasoning_effort so xAI/Grok uses its default tier.
        resp = await self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()

    async def _call_anthropic(self, prompt: str) -> dict:
        url = self.base_url or "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "system": "You are a precise JSON-only decision maker for a roguelike. Output only the requested JSON object.",
            "messages": [
                {"role": "user", "content": prompt},
            ],
        }
        resp = await self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()

    def _safe_fallback(self, reason: str) -> Dict[str, Any]:
        return {
            "command": "wait",
            "reasoning": f"[APILLMClient fallback] {reason}",
        }

    def _format_recent_turns(self, transcript: List[Dict[str, Any]], k: int = 5) -> str:
        """Return a string of the last k turns for the brain prompt.
        Renders objective history only: the command taken, the gi (goal_index)
        the *harness accepted* for that turn (after one-at-a-time +0/+1 enforcement
        in AgentTester), and the resulting game outcome (player_view + new_level).
        The model's own prior free-text reasoning is deliberately omitted to
        prevent re-anchoring on previous (possibly flawed or regressive)
        self-assessments. The bare gi numbers + cmd + result_view give the
        current model a lightweight memory of the actual sequence of accepted
        goal steps alongside the observed outcomes.

        History turns use fuller excerpts than the immediate current narrative.
        (Default k=5 provides enough recent context for reliable self-tracking.)
        """
        if not transcript:
            return ""
        recent = transcript[-k:]
        lines: List[str] = []
        for entry in recent:
            t = entry.get("turn", "?")
            cmd = str(entry.get("command") or "")[:100]
            gi = entry.get("goal_index")
            res = entry.get("result") or {}
            if isinstance(res, dict):
                # Fuller view for history turns (model needs objective outcomes to track goals)
                view = str(res.get("player_view") or "")[:600].replace("\n", " ").strip()
                nl = res.get("new_level") or ""
            else:
                view = ""
                nl = ""
            if nl:
                nl_part = f" | [LEVEL TRANSITION -> {nl}]"
            else:
                nl_part = ""
            gi_part = f" gi={gi}" if gi is not None else ""
            lines.append(f"- {t}: cmd={cmd!r}{gi_part}{nl_part} result_view={view!r}")
        return "\n".join(lines)

    async def close(self):
        await self._client.aclose()
