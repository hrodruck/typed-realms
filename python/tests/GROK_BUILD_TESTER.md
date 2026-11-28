# Grok Build Tester

**Status**: Phase D (Tell Grok and That's It) — **Operational** (June 2026)

The **Grok Build Tester** lets you tell Grok (in a Grok Build session) to autonomously drive a goal-based test run against your local game engine. You start one companion process once; after that you mostly just talk to Grok in natural language.

Grok submits a tiny request, the companion handles infrastructure (bridge + game engine), and then Grok drives the actual gameplay through a rich file protocol with full white-box visibility into every mercury-3 prompt and raw response. At the end (or when it finds problems) it produces structured bug reports with automatically captured, loadable repro snapshots.

### Ideal Phase D Experience (Current Target)

You start **one background process once**:

```powershell
uv run python -m core.headless.grok_build_tester_companion
```

Then you can say to Grok in plain English:

> "Test the game with the goals in python/data/agent_goals.txt"

Grok gives you one tiny command to run (the request helper). The companion launches everything. After that you mostly just chat with Grok while it drives via files. At the end (or when issues are found) Grok produces structured bug reports, often with automatically captured loadable repro snapshots.

## Design Principles

- The HTTP bridge stays simple and stable (no major new endpoints for this feature).
- Grok-specific intelligence lives in files + Grok's reasoning, **not** in the game engine or bridge.
- The runner is intentionally relatively "dumb" — it mostly follows instructions written by Grok in decision files.
- Everything is inspectable and resumable via files on disk.
- The pattern is designed to stay somewhat reusable (e.g. could later be driven by Claude Code or another agent).

## Current Status (June 2026)

**Phase D is operational and battle-tested.**

The full "tell Grok once, companion does the rest, Grok drives via files" flow has been exercised successfully on real goal sets (`agent_goals_recompute.txt` and `ag_torch.txt`).

Most importantly, the same live system was used to:
- Automatically discover a real game bug (fountain exit transition limbo)
- Capture high-quality previous-turn repro snapshots
- Drive the subsequent fix + verification
- Complete complex creative puzzle goals on the next level (`stones_1_v2` ramp-building with the gold shovel, climbing the raised platform, and winning via the ElevatedExit)

Key working capabilities:
- One-time `grok_build_tester_companion` (stable bridge management, proper health checks, no reload-induced restart storms).
- Automatic launch of game engine + per-run infrastructure.
- Rich file protocol (`latest_context.json`, `decisions/`, `play_log.txt` (human narrative + commands), `transcript.jsonl`, `current_turn_status.json`, `signals/`, `bugs.json`).
- `meta_action: "recompute"`, explicit + auto `snapshot` (via signals or `bug` in decisions), `load_snapshot`.
- Structured bug reporting with **automatic Turn Repro Snapshots** written to `<run>/repros/`. These are loadable with `python -m core.headless.repro_snapshot load ...` for manual investigation.
- End-to-end bug discovery + repro capture demonstrated (e.g. fountain exit transition leaving the player in an invalid "not on dungeon floor" state during the `ag_torch.txt` run).
- The **same live tester infrastructure** was later used to drive the fix verification + complex new goals on `level_stones_1_v2` (see below).

Full untruncated simulator prompts/responses remain the source of truth.

Legacy manual flows (Phase C two-command style) still work for direct control.

---

## Known Behaviors & Limitations (Phase D — "Tell Grok and That's It")

These are the practical realities that a driving brain (Grok, Claude, etc.) must internalize. They were clarified / fixed during real multi-hour runs against the `agent_goals_recompute.txt` scenario in May 2026.

### Goal Selection (Robust) + Meta Actions
- The preferred way is `"goal_index": N` (0-based) in every decision. The runner always supplies the *full* `"goals"` array in `latest_context.json` (plus the prior index). The brain inspects current game state against the whole list and declares the correct active index for the turn. This prevents the "agent thinks it must pursue an already-achieved goal" mismatch.
- `goal_index` (or legacy `advance_goal: true`) requested in the same decision as `meta_action: "recompute"` or `"pause"` is respected (applied before the meta branch).
- Legacy `advance_goal` still works as simple +1 but is no longer the recommended approach for paper goals or long runs.

### Recompute Backup Slot (Single Slot Design)
- There is only one `_recompute_backup`. Every normal `process_command` overwrites it.
- If you perform *any* normal command after a kill (even a pure flavor command like "examine the corpse" whose only purpose is to advance the goal index), you lose the ability to recompute the interesting prior action (the killing blow).
- **Recommended pattern for recompute test goals**:
  1. Reach the state you want to re-run (e.g. slime at 1 hp or just killed).
  2. Immediately issue one or more decisions with `meta_action: "recompute"` (and the original command for documentation). Include your current `goal_index` (or `advance_goal`).
  3. Only after the desired recomputes, declare the next `goal_index` (using a neutral command + `goal_index` / legacy `advance_goal` if necessary).

### Transcript Richness for Recomputes
- Recompute entries (`type: "recompute"` in `transcript.jsonl`) now contain `simulator_prompt` and `simulator_response` (full fidelity, same as `player_turn` entries). This was added so the brain has the exact LLM sample that was re-executed.

### latest_context.json Timing & Initial State
- `latest_context.json` is (re)written at the start of every `decide_next_action`.
- The very first rich context (with `player_view`/`opening_narrative`) written by the runner is immediately overwritten by the first decision wait.
- **Practical rule**: The true opening narrative is always in `transcript.jsonl` line 0 (`game_start` entry). Treat the first decision context as "state after start, before first player command."

### Windows Encoding Reality
- Simulator output (and the embedded Behaviors rules) regularly contains characters outside cp1252 (≤, ≥, curly quotes, em-dashes, U+2011, non-breaking spaces, etc.).
- The file runner and companion use `_safe_print` + pipe draining with `errors="replace"`.
- The HTTP bridge still has one raw `print()` of the full prompt (being fixed).
- When the brain needs the full untruncated prompt/response, the reliable pattern is to first write it to a UTF-8 side file from Python, then `read_file` the side file.

These behaviors are now explicitly documented in the Grok Build Tester skill so future brains do not have to discover them the hard way.

---

## Recommended Usage (Phase D — "Tell Grok and That's It")

### One-time setup (per machine / long session)

Start the companion in its own terminal:

```powershell
cd python
uv run python -m core.headless.grok_build_tester_companion
```

Leave this running. It will manage the bridge and game engine for you.

### Normal usage

Just talk to Grok:

> "Test the game with the goals in python/data/agent_goals.txt using the bridge at http://localhost:8766"

Grok will give you a very small command (using the request helper) to submit the job to the companion. You run it once, then go back to chatting with Grok.

The companion will:
- Start the bridge if needed
- Start the game engine in agent mode if needed
- Prepare the run directory
- Launch the tester

Grok then takes over driving the actual gameplay.

---

## Recommended Usage — Legacy Manual Flow (Phase C style — still supported)

### Step 1: Start the game engine + bridge

In one terminal:

```powershell
cd python
uv run uvicorn core.headless.bridge_server:app --port 8766 --reload
```

In another terminal:

```powershell
cd python
uv run python -m core.headless.run --mode agent --agent-endpoint http://localhost:8766 --max-turns 80
```

### Step 2: Tell Grok to start the tester

Just say something like:

> "Start the Grok Build Tester using the goals in `python/data/agent_goals.txt` against the bridge at `http://localhost:8766`."

### Step 3: Grok gives you two clean commands

Grok should output something like this:

**Command 1 (initialize the run):**
```powershell
uv run python -m core.headless.grok_build_tester_init `
    --goals-file python/data/agent_goals.txt `
    --bridge-url http://localhost:8766 `
    --max-turns 60
```

Run this first. It will create a fully prepared directory under `python/agent_runs/` and then print the second command.

**Command 2 (start the actual tester):**
```powershell
uv run python -m core.headless.grok_file_agent_client `
    --bridge-url http://localhost:8766 `
    --run-dir python/agent_runs/2025-05-30_1512_agent_goals `
    --max-turns 60
```

Once you run Command 2, the runner starts and Grok can begin driving the game by reading and writing files in that directory.

This is the intended Phase C experience.

4. Grok will read `latest_context.json` (which contains the full game state + the exact last prompt sent to mercury-3 and its raw response), think, and write a decision file.

5. The runner picks up the decision and submits it to the bridge.

6. Repeat until you're happy or the run ends.

7. Grok can later read the accumulated `transcript.jsonl` and any other files to produce a report.

---

## File Protocol (Phase A – Minimal)

All state lives under a run directory, for example:

```
python/agent_runs/2025-05-30_1430_test/
├── meta.json
├── goals.txt
├── current_goal_index          # text file containing e.g. "0"
├── play_log.txt                # human scannable: alternating COMMAND + PLAYER VIEW
├── transcript.jsonl
├── latest_context.json
├── decisions/
│   └── 00001.json
├── runner.log
└── final_report.json
```

### Key Files (Phase A)

**`latest_context.json`** (written by the runner, read by Grok)

Contains everything Grok needs to make a decision:
- Current game state summary
- Full `last_simulator_prompt` (untruncated)
- Full `last_simulator_response` (untruncated)
- Current goal (if any)
- Recent transcript tail

**`decisions/NNNNN.json`** (written by Grok, read by the runner)

### Phase A (basic)
```json
{
  "command": "go through the exit",
  "reasoning": "The player has explored enough..."
}
```

### Phase B (recommended)
```json
{
  "command": "bless the fountain",
  "reasoning": "This directly progresses the current goal of purifying the fountain.",
  "goal_index": 2,
  "advance_goal": false,
  "meta_action": null,
  "bug": {
    "title": "Inconsistent blessing state",
    "description": "The simulator allowed blessing the fountain twice without any narrative change.",
    "severity": "medium",
    "evidence_turns": [3, 4],
    "related_prompt_excerpt": "You bless the mystic fountain..."
  }
}
```

Supported `meta_action` values (Phase B):
- `"recompute"`
- `"pause"`
- `"abort"` (brain-initiated early termination for irrecoverable/severe problems such as impossible-to-win states after exhaustive recompute attempts; causes clean final_report + run exit so post-processing can still occur)

Grok can also include a `bug` object in any decision to record issues as they are discovered.

**`transcript.jsonl`** (append-only)

One JSON object per turn, containing the full white-box data for that turn.

**`play_log.txt`** (append-only, human-focused)

Simple text log with clear blocks for each turn: the exact `COMMAND` sent by the brain and the `PLAYER VIEW` narrative that resulted. The easiest file to read (or tail) to keep track of story progress and what commands produced what outcomes. Especially useful during long paper_goals runs.

**`current_goal_index`** (simple text file)

The index last adopted from a brain decision (or 0 at start). The brain should primarily drive via declaring `goal_index` each turn after seeing the full goals list.

**`meta.json`**

Basic run metadata (bridge URL, start time, etc.).

---

## Future Phases (High Level)

See the full approved plan at the session plan file for details.

- **Phase B**: Grok gains agency (declaring `goal_index` from the full list each turn, issuing `recompute`, writing structured bugs).
- **Phase C**: Smoother invocation (Grok generates a complete ready-to-run package), better documentation, support for concurrent runs.

---

## Concurrent Runs

Each test run lives in its own directory under `python/agent_runs/`.  
This means you can have multiple Grok Build Tester sessions running at the same time (one per Grok chat if you want), as long as they use different `--run-dir` values. No shared global state.

---

## Live Test Run on `migration` Branch (2026-05-30)

A full autonomous test was executed on this branch using `data/agent_goals_recompute.txt` (the run that specifically exercises the `recompute` meta-action after the fountain drink/spawn sequence).

**Result**: The test reached the critical "drink from the fountain" turn (which should spawn the blue slime + grant Blessing) before the runner crashed.

**Detailed findings** (Unicode crash in the runner, mojibake propagating into simulator prompts, game logic inconsistencies, etc.) are documented in:

→ [GROK_BUILD_TESTER_FINDINGS_2026-05-30.md](GROK_BUILD_TESTER_FINDINGS_2026-05-30.md)

This live run provided the first real-world validation of the Phase D companion + file-protocol architecture and exposed several blocking issues that must be fixed before the recompute goal can be reached.

## Optional Convenience (Future / Nice to Have)

A tiny helper script so Grok can submit decisions even more easily (instead of you manually creating JSON files in `decisions/`) is planned but not yet implemented.

Current workaround: Grok can tell you the exact JSON to put in a new file inside the `decisions/` folder of the active run.

## Development Notes

- All Grok-specific logic lives in `grok_file_agent_client.py`, `grok_build_tester_init.py`, and the documentation.
- The core game engine, bridge, and generic `AgentTester` remain untouched.
- The pattern is intentionally kept somewhat reusable for other agents (Claude Code, etc.).

---

## Progress Tracking

| Phase | Status      | Key Deliverable                                                              | Date       |
|-------|-------------|------------------------------------------------------------------------------|------------|
| A     | Complete    | Core file loop + `GrokFileAgentClient`                                       | 2026-05    |
| B     | Complete    | Goal advancement, `recompute`, structured bugs, final report                 | 2026-05    |
| C     | Complete    | `grok_build_tester_init` + smooth two-command manual invocation              | 2026-05    |
| D     | **Operational & Battle-Tested** | One-time companion + "tell Grok in English" flow, signals, auto-snapshots on bugs, **real bug discovery + fix validation + complex creative goal solving** (ramp building + win on stones_1_v2) | 2026-06    |

---

*This document should be kept up to date as the feature evolves.*

---

## Stable Runner Resume (for Long Main-Process Tests)

When driving the 5 sequential paper_goals (or any long) tests directly from the main Grok process (no subagents), prefer the fast path: start the companion once in a side terminal, then use the `run-sequential-tests` skill (or the request helper with `--run-id paper_goals_testXX`). The companion keeps the real runner process alive for the whole batch (no more harness ~300s bg-task kills). 

The legacy direct `uv run python -m core.headless.grok_file_agent_client --run-dir agent_runs/paper_goals_testXX --max-turns 150` (with the old kill/relaunch dance) still works and now benefits from the raised default decision timeout (1800s). Relaunching the *identical* command restores the exact prior Markov state from `last_state.json` (using the same repro snapshot + `restore_from_snapshot` machinery). The live `latest_context` will reflect the world as it was at the last saved turn; you can immediately continue with the next command for the current goal. No need to re-play early goals after a restart. Fresh runs (no last_state) behave exactly as before.

See the dedicated `run-sequential-tests` skill for the current recommended flow (single request command per named test + aggressive per-run archiving for TUI responsiveness).

The runner also best-effort-saves on errors and shutdown, and writes a "resumed" transcript entry for auditability.

See `core/headless/README.md` for the contract and recommended relaunch pattern.

## Turn Repro Snapshots (Battle-Tested in 2026-06)

The game is Markovian: the complete reproducible state for any turn is just `(objects + grid + behaviors + states)` plus the command and the exact simulator I/O that produced the observed outcome.

The tester has full support for **Turn Repro Snapshots** — self-contained JSON files that can be inspected or loaded into a live interactive session.

### Key Features (Proven in Real Runs)

- **Auto-capture on bug reports**: Including a `bug` object in a decision automatically captures a high-quality previous-turn snapshot with the bug metadata attached.
- **Explicit signals** (agent mode): `signals/snapshot`, `signals/recompute`, `signals/load_snapshot`.
- **Human mode**: `snapshot` / `load <path>` meta-commands.
- **Storage**: `<run_dir>/repros/turn_NNN_....json` (per-run, easy to share).
- **Contents**: Strict inner `state` (objects/grid/behaviors/states), full untruncated `simulator_prompt` + `simulator_response`, command, goal index, and rich metadata. No top-level `player_view` duplication (the clean narrative lives inside the simulator response).

### CLI Tool

```powershell
cd python
uv run python -m core.headless.repro_snapshot inspect agent_runs/.../repros/turn_....json
uv run python -m core.headless.repro_snapshot load   agent_runs/.../repros/turn_....json
```

`load` restores the exact Markov state using the single strict `restore_markov_state` path and drops you into a tiny REPL for experimentation.

### Real-World Use

**Bug discovery (May/June 2026)**: During the `ag_torch.txt` run the system discovered a fountain exit transition bug that left the player in an invalid "not on the dungeon floor" state (`PlayerBody.in_grid: false` while still on `level_fountain_v2`). The combination of a structured `bug` object in a decision + automatic previous-turn snapshot capture produced high-quality, loadable repro files (`repros/turn_004_..._descend.json` and `turn_005_...`).

These snapshots were used to diagnose the root cause (NewLevel filename mismatch + incorrect state application order on transition turns). The fixes (normalization + extracting persistency from the pre-transition clean state) were implemented and the tester was used to validate them.

**Complex goal execution & win (June 2026)**: Immediately after the fix, a live run on `stones_1_v2` was driven with brand-new custom goals:
- "Excavate the higher ground with the shovel to create a ramp"
- "Climb onto the higher ground"
- "Exit the dungeon"

The brain had to adapt when brute-force digging into the hard `RaisedFloorTiles` stone failed (even after heating with the torch). It successfully switched to using the gold shovel (acquired earlier) to **pile loose floor material** and construct a sturdy ramp from below. The player then climbed the ramp onto the raised platform and passed through the `ElevatedExit`, achieving a clean win (`HasWon: true`, `HasEnded: true`).

Zero bugs were reported during the entire stones run. Multiple level transitions (fountain → goblin → stones) succeeded cleanly with full inventory carry (including the golden shovel treasure required by the `AutoRefusal` rule).

This demonstrated that the tester is not only excellent at finding bugs with automatic repros, but also effective at driving sophisticated, multi-step puzzle-solving goals that require creative reasoning and adaptation.

This closes the loop on "find weird behavior → get a perfect, shareable repro → fix the bug → re-validate + solve hard goals with the same live infrastructure."

(The original design notes lived in early session plan files; the implementation is now mature and battle-tested.)
