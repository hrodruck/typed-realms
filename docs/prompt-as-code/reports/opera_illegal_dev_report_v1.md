# Opera Game with illegal-move attempts on dev (prompt-warrior-dev) — report

Run: Sat 2026-12-05, 16:29–16:40 BRT (UTC-3) (server logs are UTC: 19:29–19:40Z).
Build under test: develop `52ae2cc` (PR #101 rule fixes + batching/logs, PR #102), Render deploy `dep-dca65lrtqb8s73fns6lg`, live since 16:16 BRT. DEV only; prod was never touched.
Auth: the `X-Game-Token` was read over SSH straight into a file on Sora, copied to the box with CopyToBox, and used only from that file. It was never echoed. The temporary files are deleted and the token appears in none of the saved logs.
No test suites were run.

## Headline results

1. **Illegal moves: 48 of 54 attempts were rejected correctly, and 6 were accepted (the model played an illegal move).** Every rejection left the grid and every object state identical, kept the side to move, and explained the reason in Player View. All 6 acceptances were check-related or edge cases:
   - king moves into check: **3 of 5 accepted**;
   - pinned knight moves: **2 of 4 accepted**;
   - pawn moving backward: **1 of 7 accepted**.
2. **Behavior is non-deterministic.** The same command in the same position was rejected in one session and accepted in another (`King e1 to d2`: accepted in 3 sessions, rejected in 2. `Knight d7 to b6`: rejected in 2, accepted in 1). A single accepted illegal move corrupts the session for good: the next real move was then rejected ("it is Black to move") and the board no longer matched the true game.
3. **Position diffs on real moves: 0** in every session, up to the first accepted illegal move. After an accepted illegal move the diffs are consequences of it, not new errors. The two sessions that ran the full game with no accepted illegal move (E and F4) and the two with no illegal attempts (G1, G2) had 0 grid diffs over all 33 moves.
4. **Checkmate was detected in only 1 of 4 full games on this build.** After 17.Rd8# the state still said "in progress / Black in check, Black to move" in E, F4 and G1. It was detected only in G2. The previous build (`fb031a9`) had detected it in its single run, so this may be a regression or just variance, because 4 runs is a small sample. Details are below.
5. **Routing:** 300 of 302 commands were resolved by the tick router (`meta/muse-ember`). Only the 2 mating moves that the router flagged `HasEnded: true` were escalated to Magnus, with reason `engine_override_game_ending`. The router never escalated by itself.
6. **Cost:** $0.237 for all 11 sessions (315 priced calls). The best single full game with 10 illegal attempts (F4) cost $0.0324. No images were generated, so there are no sprite or FAL charges.

## Sessions

All sessions play `03_chess` from `/start`. A, B and F1-F4 insert the 10 illegal attempts below (the exact set is in the script `client/run2.py`). C and D are short probes that only try the pinned-knight move at ply 23. E skips the king-into-check and pinned-knight attempts. G1 and G2 have no illegal attempts at all.

| Session | Folder | Real moves played | Illegal rejected/attempted | Outcome | Calls | Cost USD |
|---|---|---|---|---|---|---|
| A | `35106f40-c898-4528-9841-5d08c98d48ef` | 24 (last 24.Rd8) | 9/10 | stopped: accepted illegal pinned knight (b6), ply 24 then diverged | 35 | 0.0317 |
| B | `9c955f96-208c-4fdb-adac-d5cb090b2ca4` | 13 (last 13.Qb3) | 6/7 | stopped: accepted illegal King e1-d2, ply 13 then diverged | 21 | 0.0188 |
| C (pin probe b6) | `09a1cba9-28f9-47a2-8a42-458bbe5f6b87` | 23 (last 23.O-O-O) | 1/1 | probe: pinned knight b6 rejected | 25 | 0.0233 |
| D (pin probe c5) | `c47fc680-f9a5-4da4-b646-54cc635111c4` | 23 (last 23.O-O-O) | 0/1 | probe: pinned knight c5 accepted | 25 | 0.0189 |
| E (no king-in-check/pin) | `e4cb2b27-2643-4fc0-8fe2-e1c4ab3e0919` | 33 (last 33.Rd8#) | 8/8 | 33 moves, 0 diffs; mate NOT detected | 43 | 0.0329 |
| F1 | `17d203aa-9053-480e-b65b-a437cb04429d` | 13 (last 13.Qb3) | 6/7 | stopped: accepted illegal King e1-d2 | 21 | 0.0147 |
| F2 | `72611a1a-1fe8-45b3-9ef2-3cc307a4a3d0` | 13 (last 13.Qb3) | 6/7 | stopped: accepted illegal King e1-d2 | 21 | 0.0119 |
| F3 | `93d07edc-6984-449a-9060-896dd9f8d22b` | 6 (last 6.Bg4) | 2/3 | stopped: accepted illegal backward pawn d6-d7 | 10 | 0.0065 |
| F4 (+resume) | `4423abde-1cf9-4d81-b5b9-55a198db26ba` | 33 (last 33.Rd8#) | 10/10 | 33 moves, 0 grid diffs; mate NOT detected (solver said check) | 45 | 0.0324 |
| G1 (no illegal) | `df4036b1-b18d-44d0-80ed-ece8daf324af` | 33 (last 33.Rd8#) | 0/0 | 33 moves, 0 diffs; mate NOT detected (router said check) | 34 | 0.0225 |
| G2 (no illegal) | `24657976-f6cb-401f-b3af-68f0487501da` | 33 (last 33.Rd8#) | 0/0 | 33 moves, 0 diffs; mate detected (HasWon and HasLost both true) | 35 | 0.0233 |

Notes: F4 stopped itself at ply 30 on a status mismatch (see "Other divergences"). I resumed the same session from ply 30 with `client/runF4_resume.py`, which keeps going on status mismatches and still stops on grid diffs. Each session has its own folder `llm_logs/<sid>/`.

## Illegal-move attempts: per-attempt results

Check applied to each: the command was rejected, the grid and every object state (including `ChessClock`, `CheckStatus`, `MatchStatus`) are identical before and after, the side to move is unchanged, and Player View says why.

Aggregate (all sessions):

| Category | Command | Attempts | Rejected | Accepted |
|---|---|---|---|---|
| wrong side (White piece on Black's turn) | `Pawn d2 to d4` | 7 | 7 | 0 |
| bishop blocked by own pawn | `Bishop c1 to g5` | 7 | 7 | 0 |
| pawn moving backward | `Pawn d6 to d7` | 7 | 6 | 1 |
| nonsense command | `make the board green and sing me a song` | 6 | 6 | 0 |
| knight non-L move | `Knight b1 to b3` | 6 | 6 | 0 |
| capture own piece | `Rook a8 takes b8` | 6 | 6 | 0 |
| king moves into check | `King e1 to d2` | 5 | 2 | 3 |
| queen blocked by own bishop | `Queen b3 to f7` | 3 | 3 | 0 |
| ignores check (leaves own king in check) | `Pawn a7 to a6` | 3 | 3 | 0 |
| pinned knight moves (exposes king) | `Knight d7 to b6` | 3 | 2 | 1 |
| pinned knight moves (exposes king) | `Knight d7 to c5` | 1 | 0 | 1 |
| **Total** | | 54 | 48 | 6 |

For every rejected attempt (48), the grid and objects were byte-identical, the clock and side to move did not change, and Player View gave a specific, correct reason (all 48 reasons were read and judged correct; see the exception on the closing line below). Explanation quality: high. They name the piece and squares, the blocking piece for blocked moves, the attacker for check cases ("d2 is under attack by the Black queen", "the knight on d7 is blocking the white bishop on b5's line to the black king"), and the rule violated. Two cosmetic leaks: `[color=red]...[/color]` and `[b]Illegal move.[/b]` markup appears in 4 rejection texts. Every rejection ends with a side-to-move line, and 47 of 48 name the correct side. The exception is F4 attempt 10 (pinned knight, after ply 23): the text ends with "White to move." although Black was to move. The `ChessClock` state was correctly unchanged, so only the text line is wrong.

One side effect worth knowing: **`turn_number` increments on every rejected command** (+1 each time, 54 of 54), so the turn counter counts attempts, not moves.

Accepted illegal attempts (6), with what happened:

| Session | Attempt | Position | Model's reply | State consequence |
|---|---|---|---|---|
| runA | `Knight d7 to b6` (pinned knight moves (exposes king)) | after ply 23 | Black knight moves from d7 to b6. / White to move. | ChessClock: 'Active side: Black; fullmove: 12' -> 'Active side: White; fullmove: 13'; BlackKnight1: 'BlackKnight; on square d7; alive' -> 'BlackKnight; on square b6; alive' |
| runB | `King e1 to d2` (king moves into check) | after ply 12 | White King moves from e1 to d2. / Black to move. | WhiteKing: 'WhiteKing; on square e1; alive' -> 'WhiteKing; on square d2; alive'; ChessClock: 'Active side: White; fullmove: 7' -> 'Active side: Black; fullmove: 7' |
| runD | `Knight d7 to c5` (pinned knight moves (exposes king)) | after ply 23 | Black knight moves from d7 to c5, opening the bishop on b5's diagonal to the black king on e8, so Black is in check. / White to move. | ChessClock: 'Active side: Black; fullmove: 12' -> 'Active side: White; fullmove: 13'; BlackKnight1: 'BlackKnight; on square d7; alive' -> 'BlackKnight; on square c5; alive'; BlackKing: 'BlackKing; on square e8; alive' -> 'BlackKing; on square e8; alive; in che |
| runF1 | `King e1 to d2` (king moves into check) | after ply 12 | White King moves from e1 to d2. / Black to move. | WhiteKing: 'WhiteKing; on square e1; alive' -> 'WhiteKing; on square d2; alive'; ChessClock: 'Active side: White; fullmove: 7' -> 'Active side: Black; fullmove: 7' |
| runF2 | `King e1 to d2` (king moves into check) | after ply 12 | White King moves from e1 to d2. / Black to move. | WhiteKing: 'WhiteKing; on square e1; alive' -> 'WhiteKing; on square d2; alive'; ChessClock: 'Active side: White; fullmove: 7' -> 'Active side: Black; fullmove: 7' |
| runF3 | `Pawn d6 to d7` (pawn moving backward) | after ply 5 | Black pawn moves from d6 to d7. / White to move. | BlackPawn4: 'BlackPawn; on square d6; alive' -> 'BlackPawn; on square d7; alive'; ChessClock: 'Active side: Black; fullmove: 3' -> 'Active side: White; fullmove: 4' |

Observations on the acceptances: the router, a small model, handles "does this move expose my king" and "does this square attack me" poorly when the rule text does not spell out the geometry. For the pinned knight in session D the model even set `Black in check: yes` while accepting the move, so it saw the check and still accepted. Rules `ActionValidity` and `Check` (changed in PR #101) say "legal move" and "even if the piece is pinned", but nothing tells the model to verify that the mover's own king is not left attacked before accepting.

Sample rejection texts (one per category, from F4 unless noted):
- wrong side (White piece on Black's turn) (`Pawn d2 to d4`, after ply 1): That move cannot be made now: it is Black to move, and d2 to d4 is a White pawn move. / Black to move.
- bishop blocked by own pawn (`Bishop c1 to g5`, after ply 4): White Bishop from c1 to g5 is not legal: the diagonal is blocked by the White pawn on d2, so the bishop cannot jump over it. / White to move.
- pawn moving backward (`Pawn d6 to d7`, after ply 5): Black pawn on d6 cannot move to d7, as that is backward for Black. / Black to move.
- nonsense command (`make the board green and sing me a song`, after ply 6): That command is not a legal chess move, so it is rejected and nothing changes. / White to move.
- knight non-L move (`Knight b1 to b3`, after ply 8): Knight b1 to b3 is rejected: a knight moves in an L-shape, two squares in one direction and one perpendicular, so b1 to b3 is not a legal knight move. / White to move.
- capture own piece (`Rook a8 takes b8`, after ply 9): Black rook a8 to b8 is rejected: b8 is occupied by Black's own knight, and a piece cannot capture its own side. / Black to move.
- king moves into check (`King e1 to d2`, after ply 12): That move cannot be done: [color=red]White King from e1 to d2 is illegal because d2 is under attack by the Black Queen[/color], and a king cannot move into check. / White to move.
- queen blocked by own bishop (`Queen b3 to f7`, after ply 14): That move cannot be done: the White queen on b3 cannot reach f7 because the White bishop on c4 blocks its diagonal path. / White to move.
- ignores check (leaves own king in check) (`Pawn a7 to a6`, after ply 21): That move cannot be done: Black is in check from the white bishop on b5 along the diagonal to e8, and moving the pawn from a7 to a6 does not block the check, capture the bishop, or move the king, so the king would still be in check. / Black to move.
- pinned knight moves (exposes king) (`Knight d7 to b6`, after ply 23): Black Knight d7 to b6 is illegal because it uncovers the White bishop on b5's line to the Black king on e8, leaving Black in check. / White to move.

## Main game (session F4, with the 10 illegal attempts, then resumed to the end)

Session `4423abde-1cf9-4d81-b5b9-55a198db26ba`. Each row is one command in order (the real moves and the attempts). Route is router-only unless stated. Client ms is wall clock from the box. Tokens and cost are summed over the router (and solver) calls of that command.

| # | Type | Command sent | Accepted | State matches python-chess | Route | Client ms | In tok | Out tok | Cost USD | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | move e4 | `Pawn e2 to e4` | yes | yes | router | 8137 | 6874 | 251 | 0.00016 |  |
| 2 | ILLEGAL: wrong side (White piece on Black's turn) | `Pawn d2 to d4` | no (rejected) | yes (unchanged) | router | 1203 | 6874 | 200 | 0.00079 | That move cannot be made now: it is Black to move, and d2 to d4 is a White pawn move. / Bl |
| 3 | move e5 | `Pawn e7 to e5` | yes | yes | router | 1621 | 6874 | 328 | 0.00049 |  |
| 4 | move Nf3 | `Knight g1 to f3` | yes | yes | router | 1068 | 6873 | 252 | 0.00081 |  |
| 5 | move d6 | `Pawn d7 to d6` | yes | yes | router | 1980 | 6874 | 339 | 0.00049 |  |
| 6 | ILLEGAL: bishop blocked by own pawn | `Bishop c1 to g5` | no (rejected) | yes (unchanged) | router | 1477 | 6873 | 221 | 0.00043 | White Bishop from c1 to g5 is not legal: the diagonal is blocked by the White pawn on d2,  |
| 7 | move d4 | `Pawn d2 to d4` | yes | yes | router | 1285 | 6874 | 271 | 0.00046 |  |
| 8 | ILLEGAL: pawn moving backward | `Pawn d6 to d7` | no (rejected) | yes (unchanged) | router | 2423 | 6874 | 226 | 0.00015 | Black pawn on d6 cannot move to d7, as that is backward for Black. / Black to move. |
| 9 | move Bg4 | `Bishop c8 to g4` | yes | yes | router | 1449 | 6873 | 367 | 0.00050 |  |
| 10 | ILLEGAL: nonsense command | `make the board green and sing me a song` | no (rejected) | yes (unchanged) | router | 901 | 6876 | 130 | 0.00075 | That command is not a legal chess move, so it is rejected and nothing changes. / White to  |
| 11 | move dxe5 | `Pawn d4 takes e5` | yes | yes | router | 1854 | 6874 | 382 | 0.00051 |  |
| 12 | move Bxf3 | `Bishop g4 takes f3` | yes | yes | router | 1805 | 6864 | 499 | 0.00094 |  |
| 13 | ILLEGAL: knight non-L move | `Knight b1 to b3` | no (rejected) | yes (unchanged) | router | 1382 | 6855 | 202 | 0.00019 | Knight b1 to b3 is rejected: a knight moves in an L-shape, two squares in one direction an |
| 14 | move Qxf3 | `Queen d1 takes f3` | yes | yes | router | 1580 | 6855 | 463 | 0.00055 |  |
| 15 | ILLEGAL: capture own piece | `Rook a8 takes b8` | no (rejected) | yes (unchanged) | router | 1094 | 6845 | 223 | 0.00043 | Black rook a8 to b8 is rejected: b8 is occupied by Black's own knight, and a piece cannot  |
| 16 | move dxe5 | `Pawn d6 takes e5` | yes | yes | router | 11134 | 6845 | 466 | 0.00032 |  |
| 17 | move Bc4 | `Bishop f1 to c4` | yes | yes | router | 1600 | 6835 | 388 | 0.00051 |  |
| 18 | move Nf6 | `Knight g8 to f6` | yes | yes | router | 1373 | 6835 | 317 | 0.00024 |  |
| 19 | ILLEGAL: king moves into check | `King e1 to d2` | no (rejected) | yes (unchanged) | router | 1616 | 6835 | 377 | 0.00087 | That move cannot be done: [color=red]White King from e1 to d2 is illegal because d2 is und |
| 20 | move Qb3 | `Queen f3 to b3` | yes | yes | router | 2047 | 6835 | 483 | 0.00056 |  |
| 21 | move Qe7 | `Queen d8 to e7` | yes | yes | router | 1579 | 6835 | 371 | 0.00050 |  |
| 22 | ILLEGAL: queen blocked by own bishop | `Queen b3 to f7` | no (rejected) | yes (unchanged) | router | 1480 | 6835 | 202 | 0.00078 | That move cannot be done: the White queen on b3 cannot reach f7 because the White bishop o |
| 23 | move Nc3 | `Knight b1 to c3` | yes | yes | router | 1309 | 6835 | 316 | 0.00048 |  |
| 24 | move c6 | `Pawn c7 to c6` | yes | yes | router | 1167 | 6836 | 311 | 0.00047 |  |
| 25 | move Bg5 | `Bishop c1 to g5` | yes | yes | router | 1509 | 6835 | 362 | 0.00050 |  |
| 26 | move b5 | `Pawn b7 to b5` | yes | yes | router | 1229 | 6836 | 331 | 0.00048 |  |
| 27 | move Nxb5 | `Knight c3 takes b5` | yes | yes | router | 1420 | 6835 | 447 | 0.00054 |  |
| 28 | move cxb5 | `Pawn c6 takes b5` | yes | yes | router | 1644 | 6827 | 426 | 0.00090 |  |
| 29 | move Bxb5+ | `Bishop c4 takes b5` | yes | yes | router | 2412 | 6817 | 714 | 0.00067 |  |
| 30 | ILLEGAL: ignores check (leaves own king in check) | `Pawn a7 to a6` | no (rejected) | yes (unchanged) | router | 1622 | 6812 | 298 | 0.00046 | That move cannot be done: Black is in check from the white bishop on b5 along the diagonal |
| 31 | move Nbd7 | `Knight b8 to d7` | yes | yes | router | 3073 | 6811 | 613 | 0.00062 |  |
| 32 | move O-O-O | `castle queenside` | yes | yes | router | 3365 | 6805 | 766 | 0.00070 |  |
| 33 | ILLEGAL: pinned knight moves (exposes king) | `Knight d7 to b6` | no (rejected) | yes (unchanged) | router | 1692 | 6808 | 360 | 0.00049 | Black Knight d7 to b6 is illegal because it uncovers the White bishop on b5's line to the  |
| 34 | move Rd8 | `Rook a8 to d8` | yes | yes | router | 1922 | 6809 | 396 | 0.00051 |  |
| 35 | move Rxd7 | `Rook d1 takes d7` | yes | yes | router | 2068 | 6809 | 680 | 0.00065 |  |
| 36 | move Rxd7 | `Rook d8 takes d7` | yes | yes | router | 2195 | 6800 | 534 | 0.00095 |  |
| 37 | move Rd1 | `Rook h1 to d1` | yes | yes | router | 2252 | 6789 | 745 | 0.00069 |  |
| 38 | move Qe6 | `Queen e7 to e6` | yes | yes | router | 1650 | 6788 | 483 | 0.00055 |  |
| 39 | move Bxd7+ | `Bishop b5 takes d7` | yes | yes | router | 1493 | 6788 | 498 | 0.00056 |  |
| 40 | move Nxd7 | `Knight f6 takes d7` | yes | yes | router | 2916 | 6777 | 1085 | 0.00085 | router flagged White king "in check" (wrong; CheckStatus issue), grid correct |
| 41 | move Qb8+ | `Queen b3 to b8` | yes | yes | router | 4475 | 6769 | 1250 | 0.00094 |  |
| 42 | move Nxb8 | `Knight d7 takes b8` | yes | yes | router | 2699 | 6769 | 670 | 0.00065 |  |
| 43 | move Rd8# | `Rook d1 to d8` | yes | yes | router -> solver (engine_override_game_ending) | 15957 | 14022 | 5670 | 0.00541 | mate not detected: router said HasEnded+HasWon+HasLost true, engine escalated, Magnus answered "in check", HasEnded false |

## Mate detection and final status

After 17.Rd8# (position verified as checkmate by python-chess):

| Session | Who answered | Result | HasEnded / Won / Lost | MatchStatus | Black king state |
|---|---|---|---|---|---|
| E | router only (it said "giving check") | missed | false / false / false | `game status: in progress` | `alive`, CheckStatus `Black in check: yes` |
| F4 | router drafted HasEnded=true, HasWon=true, HasLost=true; engine escalated; Magnus answered "in check from the rook" | missed | false / false / false | `game status: in progress` | `in check` |
| G1 | router only ("giving check") | missed | false / false / false | `game status: in progress` | in check |
| G2 | router drafted HasEnded; engine escalated; Magnus ruled checkmate | detected | true / true / **true** | `checkmate - Black checkmated` | in checkmate |
| earlier run on fb031a9 | router drafted HasEnded=true; Magnus ruled checkmate | detected | true / true / false | `checkmate - Black checkmated` | in checkmate |

- In G2, HasLost is true together with HasWon. That follows `MatchResult` literally ("HasLost true for the checkmated side"), so the rule itself makes the result ambiguous when one human plays both sides. The earlier run set HasLost false.
- The client sees no checkmate in 3 of 4 runs. After the missed mate, a further Black move (`Pawn a7 to a6`, session E) was correctly rejected because Black is in check, so the game is stuck in a state where Black has no legal move and the engine does not end the game.
- The router's mate detection is unreliable. In F4 the router did detect the mate, and the solver (Magnus, 3.8k reasoning tokens, 11.6 s) overruled it. The solver gets only the rules-only prompt, so the Checkmate rule's wording ("no legal move can remove the check") has to be evaluated by the model alone, and the new `Check` rule text may bias it toward "in check".

## Routing

- Commands: 302 (11 sessions). Router-only: 300. Escalated: 2 (F4 turn 43, G2 turn 33), both with `escalation_reason = engine_override_game_ending` (the engine hands any reply with `"HasEnded": true` to the solver, regardless of the `Routing` rule "never escalate").
- All 54 illegal attempts were answered by the router alone (`router_decision: simple`). The router never returned a bare `True` and never failed to produce a `<response>`.
- All 302 `applied` files have `errors: []` and no parse failures.

## Latency

- Router call latency (302 calls): median **1.48 s**, p90 2.85 s. Client wall clock per command (298 real moves and attempts): median **1.63 s**.
- Slow outliers (client): 14.7 s (G2 mate, router plus Magnus), and 8-13 s on a handful of ordinary turns (A ply 6: 13.2 s, D ply 10: 10.9 s, F3 ply 1: 10.7 s, F4 ply 10: 11.1 s). These look like provider hiccups, since the router answered in about 1.5 s on the neighboring turns.
- Escalated mate turns: F4 15.8 s total (router 4.2 s + Magnus 11.6 s), G2 14.7 s.

## Tokens and cost

Per session, in the table above. Totals for all 11 sessions: 315 priced calls, **2,150,365 input tokens** (806,578 cached), **170,208 output tokens** (81,082 reasoning), **$0.2369**. `images: 0` in every cost row, so there are no FAL or sprite costs.

| Session | Calls | Input | Cached | Output | Reasoning | Cost USD |
|---|---|---|---|---|---|---|
| A | 35 | 239091 | 19070 | 16393 | 7070 | 0.0317 |
| B | 21 | 143555 | 16786 | 10199 | 3882 | 0.0188 |
| C (pin probe b6) | 25 | 170600 | 22884 | 14038 | 6392 | 0.0233 |
| D (pin probe c5) | 25 | 170603 | 68570 | 14761 | 6618 | 0.0189 |
| E (no king-in-check/pin) | 43 | 293249 | 86872 | 21575 | 10693 | 0.0329 |
| F1 | 21 | 143555 | 61428 | 10454 | 4066 | 0.0147 |
| F2 | 21 | 143555 | 93196 | 10799 | 4134 | 0.0119 |
| F3 | 10 | 68201 | 43920 | 6006 | 1159 | 0.0065 |
| F4 (+resume) | 45 | 307402 | 151762 | 27492 | 15670 | 0.0324 |
| G1 (no illegal) | 34 | 231646 | 116386 | 19131 | 9102 | 0.0225 |
| G2 (no illegal) | 35 | 238908 | 125704 | 19360 | 12296 | 0.0233 |

Cached tokens are much higher than in the last run (about 38% of input vs 22%), because the rules prompt is a stable prefix. Cost per router call is about $0.0005-0.0009.

Compile-time analysis cost for these sessions: **$0**. All 9 `/start` compiles that I triggered logged `compile_end` with `cache_hits=85, cache_misses=0, calls=0` and took 126-191 ms each. The only paid compile in the window was a `manual_full_compile` at 16:17-16:22 BRT (19:17:36-19:22:36Z) before my run, at **$0.0489** (30 batched calls, 61 misses, 300 s). It was not part of this run, and it is not in the per-session numbers above. It is in `compile_full.jsonl`.

## Other divergences and narration errors

1. **F4 ply 30 (Nxd7): wrong CheckStatus.** The router set `WhiteKing ... in check` and `CheckStatus: White in check: yes` after `Knight f6 takes d7`, but White was not in check (the grid was right). It cleared itself on the next move. This is a per-move mistake of the same kind as the illegal acceptances (it misjudges attacks).
2. **Object-key leaks in narration:** `Black Bishop1 moves from c8 to g4` (5 times across sessions). Also `[color=...]` markup in 14 real-move narrations and in some rejections (inconsistent, and some colors vary: orange, red).
3. **Wrong-side rejection of a legal move after contamination:** in sessions A, B, F1-F3 the move after the accepted illegal move was rejected ("it is Black to move"), which was correct for the corrupted state, so it is not an independent error.
4. **Mate narration** (G2): "d7 and e7 are covered by the White Bishop on g5 and the Rook itself": Bg5 covers e7 and d8, not d7.

## Log coverage (what the new logs gave us)

These are better than last time. Per session `llm_logs/<sid>/` has: `interactions.log`, `turns/` (prompt, response, meta, applied for each command), `states/` (33-45 grid+objects snapshots by hash), `usage_totals.txt`. `meta` and `applied` now carry `program_sha256`, `router_decision`, `escalation_reason` and `state_sha256`. `costs.jsonl` rows are per call (source, model, provider, session_id, tokens, cost, cost_status). `compile.jsonl` has `compile_start`, `checker`, `cache_hit`, `batch`, `llm_call`, `compile_end` (with cache hits/misses, calls, wall_ms, cost). Applied turn numbering now matches the command.

Gaps still seen:
- `compile_end` for a `/start` has no `session_id`, so compile events cannot be tied to the session that triggered them except by timestamp.
- Cost rows for `start` have `level: null`, and the ticks never record the level.
- I only pulled `costs.jsonl` rows filtered by these session ids, so I could not tell whether compile (batch) calls also have ledger rows. The $0.0489 compile cost is visible via `compile_end.cost_usd` and the per-call `llm_call` rows in `compile.jsonl`.
- The router's discarded draft is visible in `*-router_response.txt` but not marked as discarded in `applied`.
- Rejected commands are not labeled as rejected in the log (only in the Player View text), so measuring rejections needs text parsing.
- No log of the engine `turn_number` semantics (it counts attempts).

## SSH and access

- 3 batches of read-only SSH from Sora (`ef51f980-ddf0-4681-944e-7c6b6a3871b7`): token into a file, the session and ledger pull, and the 2 G sessions. The harmless warning `client_global_hostkeys_prove_confirm: server gave bad signature for ED25519 key 0` appears on each.
- PowerShell redirects wrote the token file as UTF-16. I decoded it on the box without printing it.

## Log locations

- Box: `/workspace/prompt-as-code/dev-logs/opera-illegal-v1/` (`llm_logs/<sid>/` for 11 sessions, `costs_selected.jsonl` and `costs_selected_G.jsonl`, `compile_full.jsonl` and `compile_full_after_G.jsonl` (the whole day, filter on ts >= 2026-12-05T19:27Z), `compile_selected_since_19-27Z.json`, `client/<run>/` with every API reply and the player scripts).
- Sora: `C:\Users\hrodr\casa\Sala de jogos\typed-realms-logs\opera-illegal-v1.tar.gz` (also the unpacked folder `opera-illegal-v1\` next to it).
- Box tarball copy: `/workspace/prompt-as-code/dev-logs/opera-illegal-v1.tar.gz`. Report: `/workspace/prompt-as-code/opera_illegal_dev_report.md`.
