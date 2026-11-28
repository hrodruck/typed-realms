"""
LLM Agent Tester for Phase 3.

This is a powerful white-box tester that:
- Has full access to the game state
- Sees the *exact* prompts sent to the simulator LLM (mercury-3)
- Sees the raw responses
- Is given a list of goals
- Tries to achieve them while looking for inconsistencies, bugs, or prompt failures

This agent uses a (usually stronger) model to critique the simulator.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional

from ..engine import GameSession, TurnOrchestrator
from .agent_client import BaseAgentClient


class AgentTester:
    """
    Automated tester that plays the game using a pluggable agent client
    with full white-box observability.

    Goals are pursued **sequentially** (one after another).
    """

    DEFAULT_GOALS_FILE = Path(__file__).parent.parent.parent / "data" / "agent_goals.txt"

    def __init__(
        self,
        session: GameSession,
        orchestrator: TurnOrchestrator,
        agent_client: BaseAgentClient,
        goals: Optional[List[str]] = None,
        goals_file: Optional[Path] = None,
        starting_level: Optional[str] = None,
    ):
        self.session = session
        self.orchestrator = orchestrator
        self.agent_client = agent_client

        if goals:
            self.goals = goals
        else:
            self.goals = self._load_goals_from_file(goals_file or self.DEFAULT_GOALS_FILE)

        self.starting_level: Optional[str] = starting_level
        self.current_goal_index: int = 0
        self.transcript: List[Dict[str, Any]] = []
        self.decisions: List[Dict[str, Any]] = []

    def _load_goals_from_file(self, path: Path) -> List[str]:
        if not path.exists():
            print(f"Warning: Goals file not found at {path}. Using empty goal list.")
            return []

        goals = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    goals.append(line)
        return goals

    async def run(self, max_turns: int = 15) -> Dict[str, Any]:
        """Run the agent through the game while pursuing goals sequentially."""
        print("=== Agent Tester Starting ===")
        level_note = self.starting_level or "01_treasure_dungeon (default)"
        print(f"Starting level: {level_note}")
        print(f"Total goals: {len(self.goals)}")
        if self.goals:
            print(f"Current goal: {self.goals[self.current_goal_index]}")

        # Start the game (honor explicit starting_level for AI runs / custom levels like chess)
        start_result = await self.orchestrator.start_run(use_mock=False, starting_level=self.starting_level)
        self._log_turn("start", start_result, goal_index=None)

        # Print initial goal before first decision
        if self.goals:
            print(f"Starting goal #{self.current_goal_index}: {self.goals[self.current_goal_index]}")

        for turn in range(max_turns):
            if self.current_goal_index >= len(self.goals):
                print("All goals completed!")
                break

            # The agent decides what to do with full visibility
            agent_decision = await self._ask_agent_what_to_do(turn)

            command = agent_decision.get("command", "wait")
            reasoning = agent_decision.get("reasoning", "")

            # Capture raw brain decision for persistency / analysis
            self.decisions.append({**agent_decision, "turn": turn})

            # Honor explicit goal_index (0-based) returned by the brain as a *proposal*.
            # The harness enforces strictly sequential advancement (one goal at a time):
            # only +0 (continue current) or +1 (advance when evidence shows completion).
            # Larger jumps, regressions, or out-of-range values are ignored for the current pointer.
            # Raw declaration is still captured in decisions for analysis/debug.
            gidx = agent_decision.get("goal_index")
            if gidx is not None:
                try:
                    gi = int(gidx)
                    if 0 <= gi < len(self.goals):
                        if gi == self.current_goal_index + 1:
                            print(f"  → Brain advanced to goal_index #{gi}")
                            self.current_goal_index = gi
                        # gi == current: stay (command pursues the active goal); other values: ignore
                except Exception:
                    pass

            # Now that any declaration from the model has been applied, print the
            # pursuing label for THIS turn (reflecting the goal the model declared
            # for the action it is about to take).
            current_goal = self.goals[self.current_goal_index]
            print(f"\n[Turn {turn}] Pursuing goal #{self.current_goal_index}: {current_goal}")

            # Basic support for meta_action from the brain (e.g. "recompute").
            # When the brain (APILLMClient etc.) notices something amiss in the latest
            # simulator result / history (inconsistent state, wrong numbers, broken narrative,
            # harmful effects, etc.), it can return meta_action="recompute" + the command
            # it wants retried. We trigger the orchestrator recompute (restore backup +
            # fresh simulator call on the previous action) and record it specially.
            # We then continue without executing the decision's command as a normal
            # player turn -- the next ask to the brain will see the repaired view.
            meta = str(agent_decision.get("meta_action") or "").lower().strip()
            if meta == "recompute":
                print("  [META] recompute requested by brain")
                recompute_result = {}
                try:
                    if hasattr(self.orchestrator, "recompute_last_turn"):
                        recompute_result = await self.orchestrator.recompute_last_turn() or {}
                        print("  [META] recompute performed (fresh simulator result for previous action)")
                except Exception as e:
                    print(f"  [META] recompute failed: {e}")
                    recompute_result = {"error": str(e)}

                # Log as a proper recompute entry so transcript + analysis see it
                # (and future history passed to the brain includes the recomputed view).
                self._log_turn(
                    f"turn_{turn}",
                    {"type": "recompute", **recompute_result},
                    command,
                    reasoning,
                    self.current_goal_index,
                )

                if (recompute_result or {}).get("has_ended"):
                    print("Game ended during recompute.")
                    break

                # Do not fall through to a normal process_command for this decision.
                continue

            elif meta == "abort":
                print("  [META] abort requested by brain")
                # record and let the loop finish naturally or break early
                # (full abort handling can be added if needed)
                self._log_turn(
                    f"turn_{turn}",
                    {"type": "run_aborted", "command": command},
                    command,
                    reasoning,
                    self.current_goal_index,
                )
                break

            print(f"  Agent decides: {command}")
            print(f"  Reasoning: {reasoning}")

            result = await self.orchestrator.process_command(command, use_mock=False)
            # Log the *effective* (harness-enforced) goal index for this turn into the transcript.
            # This keeps the gi sequence fed back to the brain monotonic and strictly one-at-a-time.
            # The raw declared value (if any) remains in self.decisions for debugging/metrics.
            self._log_turn(f"turn_{turn}", result, command, reasoning, self.current_goal_index)

            if result.get("has_ended"):
                print("Game ended.")
                break

            if result.get("new_level"):
                print(f"Transitioned to: {result['new_level']}")

        report = self._generate_report()
        print("\n=== Agent Tester Finished ===")
        print(f"Final goal index: {self.current_goal_index} (0-based) / {len(self.goals)} total goals")
        print(f"Issues found: {len(report['issues'])}")
        if report.get("num_game_llm_calls_measured", 0) > 0:
            print(f"Game LLM latency: total {report['total_game_llm_latency_ms']} ms "
                  f"(avg {report['avg_game_llm_latency_per_turn_ms']} ms/turn, "
                  f"n={report['num_game_llm_calls_measured']})")

        return report

    async def _ask_agent_what_to_do(self, turn_number: int) -> Dict[str, Any]:
        """Ask the agent client (could be HTTP remote agent or future local LLM) what to do next."""
        state_summary = {
            "current_level": self.session.current_level_name,
            "objects": list(self.session.current_objects.keys()),
            "player_state": self.session.current_states.get("PlayerBody"),
            "last_prompt_preview": getattr(self.orchestrator, "_last_prompt_sent", ""),
            "last_response_preview": getattr(self.orchestrator, "_last_response_text", ""),
        }

        return await self.agent_client.decide_next_action(
            current_state=state_summary,
            last_simulator_prompt=getattr(self.orchestrator, "_last_prompt_sent", ""),
            last_simulator_response=getattr(self.orchestrator, "_last_response_text", ""),
            goals=self.goals,
            transcript=self.transcript,
            current_goal_index=self.current_goal_index,
        )

    def _log_turn(self, turn_id: str, result: Dict[str, Any], command: str = "", reasoning: str = "", goal_index: Any = None):
        self.transcript.append({
            "turn": turn_id,
            "command": command,
            "result": result,
            "agent_reasoning": reasoning,
            "goal_index": goal_index,
        })

    def _generate_report(self) -> Dict[str, Any]:
        all_issues = []
        for entry in self.transcript:
            if "issues" in entry.get("result", {}):
                all_issues.extend(entry["result"]["issues"])
            if entry.get("agent_reasoning"):
                # Crude extraction
                if "inconsistent" in entry["agent_reasoning"].lower() or "bug" in entry["agent_reasoning"].lower():
                    all_issues.append(entry["agent_reasoning"])

        # Collect game (simulator) LLM latencies only — these are produced by the
        # timed paths in TurnOrchestrator and are deliberately separate from any
        # brain LLM (APILLMClient) decision time.
        game_latencies = []
        for entry in self.transcript:
            res = entry.get("result") or {}
            if isinstance(res, dict):
                lat = res.get("game_llm_latency_ms")
                if isinstance(lat, (int, float)):
                    game_latencies.append(lat)

        total_lat = sum(game_latencies) if game_latencies else 0.0
        avg_lat = (total_lat / len(game_latencies)) if game_latencies else 0.0

        return {
            "goals": self.goals,
            "turns_played": len(self.transcript),
            "final_goal_index": self.current_goal_index,
            "final_level": self.session.current_level_name,
            "starting_level": self.starting_level or "01_treasure_dungeon",
            "issues": list(set(all_issues)),  # dedup
            "transcript": self.transcript,
            "decisions": self.decisions,
            "game_llm_latencies_ms": game_latencies,
            "total_game_llm_latency_ms": round(total_lat, 2),
            "avg_game_llm_latency_per_turn_ms": round(avg_lat, 2),
            "num_game_llm_calls_measured": len(game_latencies),
        }
