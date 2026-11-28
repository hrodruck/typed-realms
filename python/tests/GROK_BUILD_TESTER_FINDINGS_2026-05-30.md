# Grok Build Tester — Live Run Findings (2026-05-30)

> **Historical note (June 2026)**: Many of the critical issues documented below (UnicodeEncodeError crashes, mojibake in prompts, poor crash resilience, initial context quality) were subsequently fixed during the completion of Phase D. The companion, safe printing, snapshot auto-capture, and file-protocol runner are now stable and have been exercised on multiple successful autonomous runs (including real bug discovery with loadable repro snapshots). This document is retained for historical context.

**Branch**: `migration`  
**Goals file**: `data/agent_goals_recompute.txt`  
**Run ID**: `2026-05-30_1511_agent_goals_recompute`  
**Max turns**: 100  
**Outcome**: Aborted after 3 turns due to fatal crash in the runner (see below)

## Goals Executed
1. Approach the fountain — completed (player moved adjacent)
2. Investigate the fountain — completed (voice whispers, no state change)
3. Drink from the fountain — submitted; runner crashed during/after the mercury simulator call

The remaining goals (Defeat the blue slime, the explicit recompute test, and final defeat) were never reached.

## Later Resolution (ag_torch run + this fix)

The 2026-05-31_1117_ag_torch run (using ag_torch.txt) independently discovered a real game bug via the now-operational Turn Repro Snapshot + structured bug reporting path:

"Exit transition leaves player in 'not on dungeon floor' limbo state"

Root cause: NewLevel values emitted with .json extension (per behavior rules) did not match LevelRepository keys (stems only). Transition-turn simulator responses set in_grid=false; the harness applied those deltas before the (failing) load.

Fixed in the same session:
- Normalization of NewLevel in parser + defensive paths in repo/session.
- Correct ordering: persist extracted from pre-transition state; transition-turn deltas never applied to the old level.
- All level behavior rules updated to bare stems.
- Submission of focused exit_fountain.txt via the tester request mechanism as primary verification.

The tester infrastructure (companion + auto-snap on bug + recompute) proved its value by surfacing and preserving a reproducible case of a genuine game defect.

## Critical Issues Found in the Tester (Skill / Code)

### 1. Fatal UnicodeEncodeError on Windows (blocks all serious testing)
- **Location**: `python/core/headless/grok_file_agent_client.py:448`
  ```python
  print(f"\n  Result: {result.get('player_view', '')[:300]}...")
  ```
- **Trigger**: Any `player_view` (or reasoning) from the simulator containing `'\u2011'` (non-breaking hyphen U+2011, common in LLM output for ranges, "water‑spouting", etc.) or other characters outside Windows cp1252.
- **Effect**: The entire runner process dies with an unhandled exception. The mercury response for that turn is lost (never written to `transcript.jsonl` or `latest_context.json`). Stale `current_turn_status.json` is left behind. Companion sees the run disappear.
- **Evidence**: Same crash killed both the 1458 run (on "examine the slime corpse") and this 1511 recompute run (on the drink turn). The traceback appears at the top of `runner.log`.
- **Why it still happens**: The companion's pipe-draining thread correctly uses `errors="replace"` + UTF-8 for the log file, but the runner's own direct `print()` calls in the main decision loop have no protection.

### 2. Systemic mojibake corruption (affects game data and future LLM calls)
- Curly quotes, apostrophes, en-dashes, ≥, etc. are mangled to `�` sequences.
- Appears in:
  - `transcript.jsonl` (both `player_view` and the full `simulator_prompt`/`simulator_response` fields)
  - `runner.log` prints
  - Sometimes `latest_context.json`
- **Worst impact**: The entire rules dict (MysticFountain, Interaction "Chebyshev distance ≥1", RandomSystem "Easy ≥5", Blessing text, Removal, etc.) gets copied into every simulator prompt sent to mercury-2. Later turns receive prompts containing literal garbage like "Chebyshev distance �%�1" and "Easy �%�5".
- This is not just a display problem — it degrades the quality of the state updater LLM itself.

### 3. Poor crash / slow-LLM resilience
- No try/except around post-`process_command` prints or transcript appends.
- When the runner dies during `calling_simulator_llm`, the expensive mercury result for that turn is discarded.
- `current_turn_status.json` and companion status are left stale.
- The companion-launched "game engine" process (`run.py --mode agent`) is not actually used by the file-protocol runner (which creates its own `GameSession` + `TurnOrchestrator` + `MercuryClient`). This produces confusing status (`game_running: false`).

### 4. Initial context quality
- The very first `latest_context.json` often contains the old level-generator prompt + `"{}"` instead of the real simulator updater prompt + opening narrative.
- The "rich initial context" helper only partially mitigates this.

## Issues Observed in the Game / Simulator
- Same distance math + narrative vs. structured data inconsistency previously seen on the fountain level (Reasoning section claiming "too far" while Data Interpretation + Grid Delta proved adjacency). This was recorded as a medium bug in the 1458 run.
- The drink/spawn logic (MysticFountain + Blessing + slime creation + fountain liquid state change) is exactly the kind of complex multi-rule interaction that is most vulnerable to the corrupted prompts described above.
- The explicit recompute test goal ("run recompute a few times (max 4) until the blue slime is back") could not be executed because the run died before the slime was ever spawned.

## Files / Artifacts from This Run
- Run directory: `python/agent_runs/2026-05-30_1511_agent_goals_recompute/` (contains full `transcript.jsonl`, `latest_context.json` after turns 1-2, `runner.log`, consumed decisions, etc.)
- Goals used: `python/data/agent_goals_recompute.txt`
- Companion logs and last_result in `python/grok_tester_control/`

These directories are gitignored (see updated `.gitignore`).

## Next Steps (from this test)
1. Fix the Unicode crash + force UTF-8 / safe printing in the runner (highest priority — currently blocks reaching the recompute test).
2. Centralize encoding handling for all LLM responses, prompt construction, and file writes.
3. Improve resilience (try/except around prints + transcript writes, better status cleanup on exit).
4. Re-run the recompute goals file after the fixes.
5. Consider adding a small unit test that feeds the runner a player_view containing U+2011 and verifies it does not crash.

---
*Report generated during live autonomous test on the `migration` branch, 2026-05-30.*

---

## Resolution & Follow-up (June 2026)

The critical issues documented above (especially Unicode/mojibake in prompts and runner crashes) were fixed during the completion of Phase D.

Subsequent live runs using the companion + file protocol successfully reached and exceeded the original goals. Most notably:

- The `ag_torch.txt` run automatically discovered a real game bug (fountain exit transition leaving the player in an invalid `in_grid: false` limbo state on the wrong level). High-quality previous-turn repro snapshots were captured automatically.
- The root cause was diagnosed using those snapshots.
- The fixes (NewLevel normalization + correct pre-transition state extraction for persistency) were implemented.
- A follow-up live drive on `level_stones_1_v2` with new custom goals ("Excavate the higher ground with the shovel to create a ramp; climb onto the higher ground; exit the dungeon") succeeded completely. The agent adapted when direct digging failed, used the gold shovel to build a ramp from loose material, climbed the raised platform, and won the game via the ElevatedExit (`HasWon: true`).

Zero bugs were reported in the stones victory run. Multiple clean level transitions occurred with full inventory carry (including the golden shovel treasure required by the level rules).

The testing infrastructure proved effective for both bug discovery/fix validation and sophisticated creative puzzle solving.