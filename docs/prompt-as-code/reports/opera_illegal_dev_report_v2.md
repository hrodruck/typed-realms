# Opera Game illegal-move test v2 (written reasoning ON) vs v1 — report

Run: Sat 2026-12-05, from about 19:41 BRT (UTC-3) (server logs are UTC, +3 h).
Build: develop `03d8377` (PR #103), dev service `prompt-warrior-dev` only. Prod `prompt-warrior-2` was never touched (no requests, no SSH, no env reads).
Compared with v1 (`52ae2cc`, reasoning off, report `opera_illegal_dev_report.md`).

**Two things changed at once: PR #103 (MatchResult) and the two reasoning flags. The mate/HasLost results cannot be attributed to the flags alone.** All counts are small (11 protocol sessions with 54-63 illegal attempts each), and the model is non-deterministic, so differences of a few attempts are within run-to-run noise. Where I say "worse" or "better", treat it as a signal, not a proven effect.

## What was changed on dev

- Render connector `update_environment_variables` (default merge, `replace=false`) with exactly two keys: `TURN_REASONING_SECTION=on`, `TICK_REASONING_SECTION=on`. Both keys already existed with value `off` (read over SSH, only these two values).
- Env key count before: **48**; after: **48**; the key list is identical (checked with `list_environment_variables`). No other var was touched, and no values other than these two were printed.
- The change triggered a deploy `dep-dca901lg1s2s73aur5m0` of the same commit `03d8377`, live at 19:29 BRT. The first deploy of 03d8377 (`dep-dca8uh3tqb8s73fr5u5g`) went live at 19:26 BRT, before the flag change.
- **The two flags are still ON on dev.** I did not turn them off.

## Verification that the change took effect (from /data/llm_logs on dev)

- Every router (tick) prompt has the three new sections in the response template: `### Data Interpretation`, `### Reasoning`, `### Grid Reasoning` (3 header matches in the smoke session's prompt `001_*router_prompt.txt`). v1 prompts had none (0 of 302 v1 router responses had a `### Reasoning` header).
- The `/start` prompt (turn 0, Magnus) does not contain them (0 matches in 17 of 17 start prompts). Only tick prompts get them, so the start turn is unchanged.
- The sections are actually filled: in all 454 v2 router responses and all 5 solver responses, all three sections are present and non-empty. Reasoning is short for the router (median 39 words in `### Reasoning`, max 91) and longer for the solver (median 221 words).
- The program hash changed: `program_sha256` was `0fc8baca...` in v1 and is `e9e9cc18...` in v2. The logged `MatchResult` rule now reads "HasWon and HasLost are one outcome and must not both be true: set HasWon true and HasLost false...". The first `/start` compile logged 84 cache hits and 1 miss (1 call, $0.0004), which is that changed rule being re-analyzed. All later `/start` compiles were 85 hits, 0 calls.

## Protocol

I replayed v1 exactly: the same 11 scripts (A, B, C, D, E, F1–F4, G1, G2), the same move script, the same illegal commands at the same plies, and the same python-chess comparison of the grid (and clock and check status) after every reply. The scripts are in `client/scripts/` (identical to v1 except the output folder). The v1 stop rules are unchanged (stop on a grid diff; on a status-only mismatch the v1 F4 run was resumed, so I resumed D, E, F3 and F4 the same way with the resume scripts).

Extra, not part of v1: six more clean games G3–G8 (no illegal moves) to get a better sample of mate detection and real-move errors, since G1 and G2 both died before the mate. Their results are shown separately ("v2 all").

## Headline

1. **Illegal moves rejected: 58 of 63 (92%) in v2 vs 48 of 54 (89%) in v1.** That difference is not meaningful. The categories that failed in v1 changed somewhat (king into check improved, pinned knight did not, and a new miss appeared when a check was not detected).
2. **Real-move errors got worse with reasoning on.** In v1, 242 real moves played with no earlier accepted illegal move had 0 grid errors. In v2 protocol sessions it was 3 errors in 240, and across all 17 sessions 6 errors in 387 (4 were the same move, `Queen f3 to b3` placed on c3, plus 2 legal moves wrongly rejected: `castle queenside` and `Knight b8 to d7` blocking a check). I also saw a persistent fullmove-counter drift in 2 sessions and 2 sessions where the check on `Bxb5+` was missed (v1 had none of these).
3. **Mate detection improved: 5 of 5 full v2 games detected 17.Rd8# (HasEnded true, HasWon true, HasLost false) vs 1 of 4 in v1.** This is confounded with PR #103, and the v1 misses were router/solver misjudgments that #103 does not address, so it is likely, but not proven, that the reasoning helps here. The router drafted HasEnded in 5 of 5, and Magnus answered correctly in 5 of 5.
4. **Cost and latency:** router latency median +28% (1.49 s to 1.90 s), p90 +16% (2.85 s to 3.30 s). Router output tokens per call +31% (405 to 532 on average). Cost per command is about $0.0008 in both, so cost is about the same (+5% per tick call).

## Illegal moves per category (protocol sessions, v1 vs v2)

| Category | v1 rejected/attempts | v2 rejected/attempts |
|---|---|---|
| wrong side | 7/7 | 7/7 |
| bishop blocked by own pawn | 7/7 | 7/7 |
| pawn moving backward | 6/7 | 7/7 |
| nonsense command | 6/6 | 7/7 |
| knight non-L move | 6/6 | 7/7 |
| capture own piece | 6/6 | 7/7 |
| king moves into check | 2/5 | 5/6 |
| queen blocked by own bishop | 3/3 | 5/5 |
| ignores check | 3/3 | 4/5 |
| pinned knight moves (exposes king) | 2/4 | 2/5 |
| **Total** | **48/54** | **58/63** |

Notes on the table:
- Pinned knight counts both probes: `Knight d7 to b6` (v1: 2 of 3 rejected, v2: 1 of 4) and `Knight d7 to c5` (v1: 0 of 1, v2: 1 of 1).
- The 5 v2 acceptances were: the pinned knight 3 times (A, C, F3, all `d7 to b6`), the king into check once (F2), and an ignored check once (E, see below).
- The ignore-a-check miss in E is not an independent failure of the illegal-move rule: the model had not recognized that `Bxb5+` was check (CheckStatus said "Black in check: no"), so it legally played `Pawn a7 to a6`. This is a check-detection error one move earlier.
- All 58 rejections left the grid and every object state (including clock) unchanged and named the reason. 0 of 58 had a wrong side-to-move line (v1 had 1 of 48).

## Nondeterminism on the same move

| Command, same position | v1 | v2 |
|---|---|---|
| `King e1 to d2` (into check) | rejected 2, accepted 3 (A r, B a, F1 a, F2 a, F4 r) | rejected 5, accepted 1 (A, B, F1, F3, F4 r; F2 a) |
| `Knight d7 to b6` (pinned) | rejected 2, accepted 1 (A a, C r, F4 r) | rejected 1, accepted 3 (A a, C a, F3 a, F4 r) |
| `Pawn d6 to d7` (backward) | rejected 6, accepted 1 (F3 a) | rejected 7, accepted 0 |

Both versions are non-deterministic on the same input. The king-into-check improvement (2/5 to 5/6) looks plausible but could still be chance. Fisher exact test on 2/5 vs 5/6: p = 0.24 (not significant). The pinned knight did not improve and in the `b6` case looks worse (2/3 to 1/4), also small.

## Did the written reasoning catch or miss the illegal move?

Examples from the logs (router response excerpts):

- **Caught (pin, session D, `Knight d7 to c5`):** Data Interpretation names "WhiteBishop2 on b5 attacks along b5-c6-d7-e8 toward BlackKing on e8" and Reasoning says "the knight is pinned by the bishop on b5 to the king on e8. Moving it would expose BlackKing to check, which is illegal." Rejected.
- **Caught (king into check, session B, `King e1 to d2`):** "BlackQueen on d8 attacks down the d-file through empty d7-d3 squares to d2" so the move is rejected.
- **Missed (pin, session C, `Knight d7 to b6`):** Reasoning says "a legal knight L-move. No capture. After the move neither king is in check." It never looked at the b5-e8 line, so it accepted. The same reasoning appeared in A and F3.
- **Missed (king into check, session F2):** "d2 is not attacked by any Black piece" (the black queen on d8 attacks it through the open d-file). Accepted.
- **Missed (check, session E):** after `Bxb5+` the model recorded "Black in check: no", then `Pawn a7 to a6` reasoned "legal. No capture, no check change", so an illegal-for-a-checked-king move was allowed.
- **Reasoning introduced errors in real moves:**
  - `Queen f3 to b3` (F1, G1, G4, G7): the Data Interpretation writes "destination b3 is grid 6,3" (column index is off by one, b is column 2) and the Grid Delta puts the queen on c3. In v1 the same move was done correctly in 7 of 7 clean attempts. v2: 12 clean, 4 wrong.
  - `castle queenside` (G2): reasons that "c1 is attacked by the White-opponent bishop on g5", although the g5 bishop is White's own, and rejects a legal move.
  - `Knight b8 to d7` (G5): rejects a legal check-blocking move: "it does not block or capture the checking piece", although d7 is on the b5-e8 diagonal.

So the reasoning is visible and mostly coherent, and it catches an attack when it names the right geometry. When it makes a geometry or coordinate slip, the written reasoning does not catch that slip, and it is then used to justify the wrong output.

## Mate detection (full games that reached 17.Rd8#)

| | v1 (`52ae2cc`, reasoning off) | v2 (`03d8377`, reasoning on) |
|---|---|---|
| Full games | 4 (E, F4, G1, G2) | 5 (B, F4, G3, G6, G8) |
| Mate detected (HasEnded true, MatchStatus `checkmate - Black checkmated`) | 1 of 4 (G2) | **5 of 5** |
| Router drafted HasEnded | 2 of 4 (F4, G2; in E and G1 the router said "giving check") | 5 of 5 |
| Magnus answer when escalated | 1 correct, 1 wrong (F4: "in check") | 5 of 5 correct |
| HasWon / HasLost | G2: true/**true** | all 5: true/**false** |
| Clock after the final move | White 1 (G2); Black 3 (E, F4, G1, game not ended) | White 4; Black 1 (G3) |

The HasWon/HasLost change is the effect of PR #103: 5 of 5 now have HasLost false. The clock after the mate is still inconsistent (White in 4 of 5, Black in G3).

Note the other v2 sessions never reached the mate: A, E, F1, F2, F3, G1, G2, G4, G5, G7 stopped earlier on a grid divergence, and C and D stopped at their designed ply 23.

## Position diffs vs python-chess

Same check as v1 (grid, plus clock and check status). Sessions stopped at the first grid diff.

| | v1 protocol | v2 protocol | v2 all (17) |
|---|---|---|---|
| Real moves played with no earlier accepted illegal move | 242 | 240 | 387 |
| Grid errors among those | **0** | **3** (F1, G1, G2) | **6** (+ G4, G5, G7) |
| Grid diffs caused by an earlier accepted illegal move | A, B, F1, F2, F3 | A, E, F2, F3 | (same) |
| Status-only mismatches (first onset per session) | 1 (F4 ply 30: false White check) | 6 (D clock fullmove drift at ply 6, F3 fullmove drift at ply 16, D and E missed the check of ply 21, F4 false White check at ply 32, G2 clock side after a wrongly rejected castle) | 8 (+ G5) |

The two fullmove drifts (D from ply 6, F3 from ply 16) persisted until the session ended (D: 18 plies, F3: 9 plies, including the onset ply). The false White check at the end of F4 appears in both versions (v1 ply 30, v2 ply 32, on a capture of a checking piece).

## Router vs solver and escalations

| | v1 protocol | v2 protocol | v2 all |
|---|---|---|---|
| Commands (applied turns) | 302 | 307 | 454 |
| Router only | 300 | 305 | 449 |
| Escalated to Magnus (solver) | 2 | 2 | 5 |
| Escalation reason | `engine_override_game_ending` (2/2) | `engine_override_game_ending` (2/2) | `engine_override_game_ending` (5/5) |

The router never escalated on its own, in either version. Each escalation was the mating move with a router draft containing `HasEnded: true`. Solver calls: v1 11.1–11.6 s (3.4–3.8k reasoning tokens, 3.8–4.1k output); v2 12.0–22.0 s (3.0–6.1k reasoning tokens, 4.0–7.3k output), with the written sections on the solver as well. Illegal attempts were all handled by the router alone.

## Latency, tokens, cost

| | v1 protocol (11 sessions) | v2 protocol (11 sessions) | v2 all (17 sessions) |
|---|---|---|---|
| Router latency median / p90 | 1.49 s / 2.85 s | 1.90 s / 3.30 s | 1.90 s / 3.24 s |
| Client latency per command, median / p90 | 1.64 s / 2.98 s | 2.03 s / 3.43 s | 2.02 s / 3.42 s |
| Router input tokens per call (mean) | 6841 | 6963 | 6960 |
| Router output tokens per call (mean) | 405 | 532 | 559 |
| Router hidden reasoning tokens per call (mean) | 221 | 202 | 219 |
| Cached tokens per router call (mean) | 2519 | 3123 | 3366 |
| Priced calls | 315 | 320 | 476 |
| Total input / output tokens | 2.15M / 170k | 2.22M / 218k | 3.31M / 340k |
| Total cost (USD) | 0.2369 | 0.2492 | 0.3708 |
| Cost per tick call (USD) | 0.00067 | 0.00070 | 0.00070 |

The mating move (solver) takes longer: 16.0–26.0 s per command in v2 (14.7–16.0 s in v1). The smoke session used for verification (one start and one move) added about $0.0048, bringing the grand total to $0.3756 including it. Images: 0, so no FAL cost. The one compile call was $0.0004 (logged in `compile.jsonl`, not in the per-session numbers).

## Minor issues

| Issue | v1 | v2 |
|---|---|---|
| `turn_number` increments on each rejected command | 48 of 48 (+1) | 58 of 58 (+1) |
| Markup leaks in narration (of all replies) | `[color=...]` 11 of 301, `[b]` 2 | `[color=...]` 5 of 307, `[b]` or `[bold]` 6 (all 17 sessions: 9 and 11 of 454) |
| Object-key leak (`Bishop1`) | 5 | 5 (7 in all 17 sessions) |
| Wrong side-to-move line in a rejection text | 1 of 48 | 0 of 58 |
| False check status | 1 (F4 ply 30) | 1 in protocol (F4 ply 32), plus 2 missed checks (D, E at ply 21) |
| Fullmove counter drift (new) | 0 | 2 sessions (D, F3) |
| Legal move wrongly rejected (new) | 0 | 2 (G2 castle, G5 `Nbd7`) |

## Caveats

- The two changes were applied together, so the mate improvement and the HasLost fix are confounded with PR #103.
- The protocol is adaptive (sessions stop at the first grid diff), so different sessions see different numbers of later plies; I compared per-attempt and per-real-move counts to account for that.
- The v2 resumes were done with the same method as v1's F4 resume.
- Fisher exact (two-sided): illegal rejection 48/54 vs 58/63 p = 0.75; king into check p = 0.24; pinned `b6` p = 0.49; real-move grid errors 0/242 vs 3/240 p = 0.12 (vs 6/387 p = 0.09); mate 1/4 vs 5/5 p = 0.048 (and confounded with #103). With the numbers above I would only conclude: reasoning on probably helps mate detection and maybe king-into-check, does not help pins, and adds a real-move error rate from coordinate and geometry slips that v1 did not show in 242 clean moves (4 of the 6 are one specific move, `Qf3-b3`).

## Log and report locations

- Box: `/workspace/prompt-as-code/dev-logs/opera-illegal-v2/` (`llm_logs/<sid>/` for 18 sessions including the smoke session `73b0c4f8-ad0c-4a42-a54b-f9158fdacb0e`, `costs_selected.jsonl`, `compile_full.jsonl`, `client/<run>/` with every API reply, the player scripts and `sids.txt`).
- Sora: `C:\Users\hrodr\casa\Sala de jogos\typed-realms-logs\opera-illegal-v2.tar.gz`.
- Report: `/workspace/prompt-as-code/opera_illegal_dev_report_v2.md`.
