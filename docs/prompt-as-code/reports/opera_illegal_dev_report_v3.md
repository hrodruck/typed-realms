# Opera Game illegal-move test v3 (router reasoning effort `low`) — report

Run: Sun 2026-12-06, about 07:16–07:27 BRT (UTC-3) (server logs are UTC, +3 h).
Build: develop `03d8377` (PR #103), dev service `prompt-warrior-dev` only. Deploy `dep-dcaja5brjlhs73a741u0` was already **live** (finished 07:13:33 BRT, commit `03d8377`, trigger `api`) when I checked; I did not wait and I did not change any env vars. Prod `prompt-warrior-2` was never touched (no requests, no SSH, no env reads).

Compared with v1 (`52ae2cc`, reasoning sections off, router effort `minimal`, no PR #103) and v2 (`03d8377`, written reasoning sections on, router effort `minimal`). **v2 numbers below are the 11 protocol sessions only** (the extra clean games G3–G8 are excluded). v3 also ran only those 11 sessions, with the same illegal commands at the same plies, and the same python-chess grid/clock/check comparison. No resumes were needed: unlike v1/v2, no session stopped on a status-only mismatch.

The only intended change since v1 is router effort `low`. v3 shares PR #103 with v2, so mate/HasLost results are still confounded with that rule change versus v1. Counts are small; the model is non-deterministic.

## Confirmations

- Written reasoning sections are **off**, as in v1: 0 of 385 router prompts and 0 of 385 router/solver responses contain `### Data Interpretation`, `### Reasoning`, or `### Grid Reasoning` (v2 protocol had them in 307 of 307).
- The router actually ran with hidden reasoning tokens: **0 of 385 router calls had `reasoning_tokens = 0`** (min 122, median 414, mean 485). That is more than double v1/v2 (`minimal`: mean 221 / 202, median 203 / 201). This is the log evidence that effort is `low` rather than `minimal`. The request body in `interactions.log` does not record the effort field itself.
- `program_sha256` is `e9e9cc18…`, same as v2 (the PR #103 program). All 11 `/start` compiles were cache hits (85 hits, 0 misses, 0 calls, $0).

## v1 vs v2 protocol vs v3

| Metric | v1 (`minimal`, sections off, no #103) | v2 protocol (`minimal`, sections on, #103) | v3 (`low`, sections off, #103) |
|---|---|---|---|
| Illegal moves rejected | 48/54 (89%) | 58/63 (92%) | **65/69 (94%)** |
| King into check | 2/5 | 5/6 | **6/6** |
| Pinned knight | 2/4 | 2/5 | 3/7 |
| Backward pawn | 6/7 | 7/7 | 7/7 |
| Ignoring a check | 3/3 | 4/5 | 7/7 |
| `King e1 to d2` (same position) | rejected 2, accepted 3 | rejected 5, accepted 1 | **rejected 6, accepted 0** |
| Full games that reached 17.Rd8# | 4 | 2 | 6 |
| Mate detected (`HasEnded` true, checkmate) | 1/4 | 2/2 | **4/6** |
| HasWon / HasLost when detected | true / **true** (the one case) | true / false | true / **false** (all 4) |
| Router drafted `HasEnded` | 2/4 | 2/2 | 5/6 |
| Magnus answer when escalated | 1 correct, 1 wrong | 2/2 correct | 4 correct, **1 wrong** (B) |
| Real-move grid errors (no earlier accepted illegal) | 0/242 | 3/240 | **0/313** |
| Legal moves wrongly rejected (independent) | 0 | 1 (`castle queenside` in G2; the other two v2 grid errors are `Qf3-b3` placed on c3) | **0** |
| Router self-escalation | 0 (2 overrides on mate) | 0 (2 overrides on mate) | 0 (**5** overrides on mate, all `engine_override_game_ending`) |
| Router latency median / p90 | 1.49 s / 2.84 s | 1.90 s / 3.30 s | **2.22 s / 3.76 s** |
| Router output tokens per call (mean) | 405 | 532 | **677** |
| Router hidden reasoning tokens per call (mean) | 221 | 202 | **485** |
| Cost per tick call | $0.00067 | $0.00070 | $0.00073 |
| Total cost (USD), 11 sessions | 0.2369 | 0.2492 | **0.3215** |

v3 total cost is higher mainly because more sessions finished the game (6 full games and 5 solver calls vs 2 in each earlier protocol set), not because the per-tick price jumped. 401 priced calls, 0 images, 0 compile cost.

## Notes

- **Pins are still the weak category.** The only accepted illegal moves in v3 were pinned-knight tries: `Knight d7 to b6` accepted in A, F2 and F4, rejected in C, F1 and F3; `Knight d7 to c5` accepted in D (0/1). After those accepts the next legal move failed because the side-to-move was already wrong. That is a consequence of the accepted illegal move, not an independent real-move error.
- **`e1-d2` was consistent in this sample** (6/6 rejected). That is still a small sample; v1 and v2 were mixed on the same command.
- **Mate detection is mixed, and one miss is Magnus, not the router.** In B the router drafted `HasEnded: true`, `HasWon: true`, `HasLost: false` and the engine escalated; Magnus answered `HasEnded: false` (only "in check"), so the game stayed in progress (clock on Black). In F3 the router itself treated `Rd8#` as a check and did not escalate (4.1 s). E, F1, G1 and G2 were detected correctly with `HasLost` false. Clock after a detected mate is still inconsistent (White in E, F1, G2; Black in G1).
- **No v2-style real-move slips.** v2's coordinate error on `Queen f3 to b3` (placed on c3) and the wrongly rejected queenside castle did not appear in these 313 clean real moves. That supports treating those v2 errors as a written-reasoning effect, not as a PR #103 effect.
- No status-only onsets (v1 had 1, v2 protocol had 4). No fullmove-counter drift, no missed check on `Bxb5+`.
- The router never escalated on its own. Every solver call was the mating move with a router draft containing `HasEnded: true`.

## Log locations

- Report: `/workspace/prompt-as-code/opera_illegal_dev_report_v3.md`
- Box: `/workspace/prompt-as-code/dev-logs/opera-illegal-v3/` (`llm_logs/<sid>/` for the 11 sessions, `costs_selected.jsonl`, `compile_full.jsonl` from 07:12 BRT onward, `client/<run>/` with every API reply, the player scripts and `sids.txt`)
- Sora: `C:\Users\hrodr\casa\Sala de jogos\typed-realms-logs\opera-illegal-v3.tar.gz`

Session ids: A `27137611-2419-4de6-acd8-80cf22aa6b67`, B `7f26f060-094d-4649-9e5a-fd9743481524`, C `1840d055-2fb6-4d9d-ae44-aa98f017291b`, D `fd7782e2-3a7d-4310-bbd1-f05fc565c603`, E `8dcf7a6f-5ded-4700-92a9-5de47086f338`, F1 `1bd73ae3-7a26-4573-90df-74b54b54dceb`, F2 `756773a1-26d0-4dfe-8f52-f86b160e57f3`, F3 `20aed30f-f406-4885-b801-d86c3e4f2247`, F4 `7906392e-1eff-4673-9b68-6bb354df49bd`, G1 `831c42f1-1cb4-4243-8473-29f83bfcd0ac`, G2 `462e2e17-08c6-4004-88b4-c7de13e99158`.
