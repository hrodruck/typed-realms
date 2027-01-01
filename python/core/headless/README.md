# Headless Runner (Human Play + Agent Testing)

This is the main way to run the full game logic headlessly with the real game simulator (`LLM_PROVIDER`, Celeris Magnus by default).

There are two modes:

- `--mode human` — You play directly in the terminal (recommended starting point)
- `--mode agent` — An external brain (Grok, Claude, local LLM, etc.) controls the game

## 1. Human Mode — Direct Terminal Play (Best for testing + chatting with me)

This is the clean interactive REPL you asked for:

```powershell
cd python
uv run python -m core.headless.run --mode human
```

Optional but recommended (shows the goal list for context):

```powershell
uv run python -m core.headless.run --mode human --goals-file data/agent_goals.txt
```

Inside the game you get:

- Normal narrative responses after every command (this is the primary game output)
- Special commands:
  - `last` / `debug` — show the **exact prompt** that was sent to mercury-3 + the raw response (full white-box visibility)
  - `recompute` / `undo` — restore previous state and re-run the last command (great for debugging bad simulator output)
  - `goals` — show the goal list (only if you started with `--goals-file`)
  - `help` — list everything
  - `quit` — exit

This mode gives you everything you need to just play and occasionally say "hey Grok, looking at this state, what should I do?"

## 2. "Just Chat With Grok" Flow (no bridge required)

1. Run human mode (command above).
2. Play a few turns normally.
3. When you want advice, simply copy the latest narrative response the game printed (the text that came back after your last command). That is the authoritative player view.
4. Paste it here + tell me in normal English what you're thinking. You can also type `last` first if you want the full raw simulator output + the exact prompt that produced it.
5. I reply with the exact command (e.g. `go through the exit` or `bless the fountain`).
6. You paste/type that command into the `> ` prompt and continue.

This is currently the lowest-friction way to play while talking to me naturally.

## 3. Agent Mode + Bridge (for remote / automated agents)

Only use this when you want an external process (another LLM, Grok Build running in another window, etc.) to drive the game automatically.

See the older "Bridge" section below if you need that.

## Bridge + Agent Mode (Advanced / Remote Control)

Use this only when you want a separate agent (running on your machine or elsewhere) to automatically control the game.

### Quick Start (bridge)

```powershell
# Terminal 1 - bridge (receives decisions from agents or you via curl)
cd python
uv run uvicorn core.headless.bridge_server:app --port 8766 --reload

# Terminal 2 - game, controlled via the bridge
uv run python -m core.headless.run --mode agent --agent-endpoint http://localhost:8766 --max-turns 30
```

When using the bridge, the game prints a decision request and waits. You (or an agent) can respond with:

- Simple one-liner (easiest when chatting with me):
  ```powershell
  curl -X POST http://localhost:8766/command -H "Content-Type: application/json" -d '{"text": "go through the exit"}'
  ```

- Or the richer `/submit_decision` endpoint.

### Bridge Endpoints

| Method | Endpoint             | Purpose |
|--------|----------------------|---------|
| POST   | `/decide`            | Game sends full context + waits for decision |
| POST   | `/submit_decision`   | Structured decision from an automated agent |
| POST   | `/command`           | Super simple: `{"text": "your command here"}` |
| GET    | `/status`, `/last_turn` | Clean human-readable state (great for pasting) |
| GET    | `/health`            | Health check |

The bridge still exists for cases where you want true separation between the game process and the "brain".

## Architecture Notes

- `TurnOrchestrator` + `GameSession` own all game logic and the exact v2 prompts.
- The real simulator client comes from `LLM_PROVIDER` via `create_llm_client` (Celeris Magnus when unset).
- Human mode = direct REPL on top of the orchestrator.
- Agent mode + `HttpAgentClient` / bridge = external brain can drive it with full white-box visibility (every prompt, every raw response, full state, goals, transcript).

**Runner resume (stable long-running tests)**: The `grok_file_agent_client` runner now automatically persists the Markov game state (objects/grid/behaviors/states + last simulator I/O) to `last_state.json` in the run dir after turns and on exit. On (re)launch for the *same* `--run-dir` it restores via the canonical `restore_from_snapshot` / `restore_markov_state` path instead of always resetting to the fountain. This makes relaunch after harness timeouts, kills, or manual restarts seamless—the brain sees a continuous world and transcript. Old run dirs without a last_state fall back to fresh start (backward compatible).

## Grok Build Tester (Conversational Agent Testing)

The recommended way to let **Grok** autonomously run goal-based tests is the Phase D companion flow (one terminal + natural language to Grok). This flow has been battle-tested on real bug discovery, fix validation, and complex creative goal solving (including winning the game on `stones_1_v2`).

See the dedicated guide:

→ **[tests/GROK_BUILD_TESTER.md](../tests/GROK_BUILD_TESTER.md)**

**Primary experience**: Start the companion once:

```powershell
uv run python -m core.headless.grok_build_tester_companion
```

Then just tell Grok in natural language:

> "Test the game with the goals in python/data/agent_goals.txt"

Grok responds with one safe command (the request helper). The companion (already running with the key) launches everything. Grok then drives via files with full white-box visibility into every mercury-3 prompt and raw response. The system has successfully handled multi-level transitions, inventory carry across levels (including required treasures), and sophisticated puzzle goals requiring adaptation.

Full current documentation (companion, signals, auto snapshots, file protocol):

→ **[tests/GROK_BUILD_TESTER.md](../tests/GROK_BUILD_TESTER.md)**

---

## AI Player Harness (Recommended for Parallel / Batch Goal Runs)

For workloads like "run the same goal list many times, possibly in parallel, with a powerful LLM deciding commands dynamically based on the current turn only", use the new lightweight harness:

```powershell
# Single run (you supply the brain LLM via API)
uv run python -m core.headless.ai_player \
    --goals-file data/goals.txt \
    --max-turns 30 \
    --run-id my_run_01 \
    --llm-provider anthropic \
    --model claude-3-5-sonnet-20241022 \
    --api-key $ANTHROPIC_API_KEY
```

Parallel (tens of instances — just launch many processes):

```powershell
parallel -j 30 'uv run python -m core.headless.ai_player \
    --goals-file data/goals.txt --max-turns 30 \
    --run-id run_{} --llm-provider ... --api-key ...' ::: $(seq -w 01 30)
```

Each instance is a completely independent closed box. It uses the real `TurnOrchestrator` + Mercury simulator, pursues goals sequentially via the existing `AgentTester`, calls your chosen LLM API with only the *current turn* information, supports `meta_action: "recompute"` and explicit `goal_index` from the brain, and now writes a full set of artifacts (goals.txt, final_report.json, transcript.jsonl, decisions/*.consumed.json, play_log.txt, bugs.json) into the run dir.

After a run (or batch), each run directory under `ai_runs/` contains the artifacts needed for later analysis (`goals.txt`, `final_report.json`, `transcript.jsonl`, and the rest listed above).

See `python/core/headless/ai_player.py` and `ai_player_client.py` for the (very small) implementation. The heavy lifting (goal tracking, logging, recompute, simulator, state) is all reused from the stable core.

This approach avoids the complexity and desync issues of the older GrokFileAgentClient + companion "tell Grok to pre-write everything" flow for this use case.

(The old autonomous tester is still present for other scenarios, but for goal-directed batch runs with an external model we recommend the AI Player harness.)

## Future

- `LocalLLMAgentClient` (direct LLM calls from the same process, no HTTP) is still planned for fully local agent testing.
- Record/replay of full transcripts (with exact simulator prompts) is planned.

## Model latency benchmark (`bench_models`)

Plays the same commands in a fresh session per model config. By default it plays the One Tool
dungeon: it starts in `00_prompt_warrior` (the holding cell), then goes into `prompt_warrior_medusa`, using
`core/headless/bench_commands_one_tool.txt` (cot, key, slate, door, summon a mirror, Medusa).
**It makes paid API calls** with the keys in `python/.env` (`CELERIS_API_KEY`, and
`OPEN_ROUTER_API_KEY` for `muse-ember`).

```powershell
cd python
uv run python -m core.headless.bench_models --level 00_prompt_warrior --commands core/headless/bench_commands_one_tool.txt
```

Output goes to `bench_runs/bench_<time>/` (or `--out-dir DIR`):

- `turns.csv`: one row per turn for every config: level, wall time, LLM time, tokens (Celeris reports them; OpenRouter leaves them blank), narration length, number of objects and cells changed, and any error.
- `summary.txt`: median / mean / p90 seconds per config (also printed at the end).
- `logs/<config>-run<N>.jsonl`: one JSON object per turn with the command, the full narration, the raw simulator reply, the prompt size, the object field changes and grid cell changes (`state_diff`), the level transition and win/loss flags, timings, tokens and errors. Each line is written as the turn finishes, so a crashed run still keeps its log.

Options:

- Configs (default all): `magnus-low`, `magnus-nothink` (Magnus with thinking off), `celeris-1`, `muse-ember`
  (`meta/muse-ember` on OpenRouter, effort low). Pick some with `--configs magnus-low,muse-ember`.
- Add your own with `--configs-file my.json`: `{"ember-max": {"LLM_PROVIDER": "openrouter", "OPEN_ROUTER_MODEL": "meta/muse-ember", "OPEN_ROUTER_REASONING_EFFORT": "max"}}` (`""` unsets a variable).
- `--repeat 3` runs each config three times.
- `--dry-run` checks the setup with the engine's mock responses and makes no API calls.
