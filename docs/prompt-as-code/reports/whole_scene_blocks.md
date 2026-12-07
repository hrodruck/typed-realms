# Whole-scene blocked check, 03_chess @ origin/develop 03d8377 (unmodified)

Script: `/workspace/prompt-as-code/whole_scene_blocks.py` (sibling of `whole_scene_check.py`).
No compiler changes, no PR, merge or deploy, no Render env changes, prod untouched.
Level: the same unmodified develop file as the single-call test (loose "is legal when" sentence, no king-safety invariant).

## Design

**Block size.** Concepts are packed in glossary order, never splitting a concept. The packing cap is 14 invariants, which on this level yields 4 even blocks: 13, 14, 14, 14.

| Block | Invariants | Concepts |
|---|---|---|
| 1 | I1–I13 (13) | ChessTurn, ActiveSide, SideToMoveLine, WhiteMove, BlackMove, HotseatCommander |
| 2 | I14–I27 (14) | Square, Forward, Pawn, Rook, Knight, Bishop, Queen |
| 3 | I28–I41 (14) | King, Capture, Check, CheckmatePosition, StalematePosition, FloorLayer, Occupancy, WorldConsistency, UpdatePayload |
| 4 | I42–I55 (14) | SquareRecord, SpriteAppearance, InstanceIdentity, ActionAcceptance, RoutingDecision, PlayerViewMarkup, NarrationDetail |

WhiteMove/BlackMove stay in block 1; Capture/I30 stays in block 3, so the two findings we care about are not split.

**Why 14, and the 60% cap target.** The model output cap is 16,384 tokens including reasoning, so 60% is 9,830. In the single-call test, xhigh reasoning was already ~12,287 tokens on every call, which alone is 75% of the cap. I still packed 4 blocks so that the visible JSON would stay small (~14 short verdicts) and leave a buffer if reasoning ever shrank. It did not: every block again used 12,287 reasoning tokens. Measured cap use was 79–85%, so the 60% target was missed. The cause is flat reasoning, not the answer body (completion text is only about 700–1,600 tokens, 4–10% of the cap). Smaller blocks would make this worse (more calls × 12k reasoning). Two or three larger blocks would have the same reasoning floor and less JSON headroom.

**Answer format.** I kept the compact format (ids, `v` = G/V/N, `carries`, `ev`, `why`). I could have restored the verbose format: 14 verbose rows would add roughly 800 tokens, still under 16,384 (around 88% with the same reasoning). I kept compact because we were already over the 60% target due to reasoning, and the earlier full-scene verbose run hit the cap.

**Loopholes.** Each block reports loopholes only against its own invariants. Rule-vs-rule contradictions that are not tied to any invariant are Task 3 in the last block only, so they are not repeated four times. Dedup of loopholes is by the set of (rule, quote) pairs, within a sample and in the union. This does **not** collapse "the same issue stated against Rook, Knight, Bishop, Queen, WhitePlayer and BlackPlayer", because those are different quote sets. That N-fold pattern remains inside a block.

**Cache.** Every block still includes the full scene, so any edit invalidates all blocks. There is no useful per-block cache.

## A file-race on sample 2 (please read this first)

Sample 1 completed cleanly. Sample 2 was launched twice onto the same outdir (a failed heredoc start, then a file-based rerun, and a concurrent retry after 429s). One process (A) finished a full 55/55 pass in 68.9 s at $0.04304, 0 invalid quotes, 0 errors. A second process (B) then overwrote `sample2.json` and blocks 2 and 4. Blocks 1 and 3 from process A are still on disk. I did **not** spend a third full sample: recorded spend is already $0.1065, and another $0.043 would have exceeded the $0.12 cap.

I therefore treat sample 2 as: a logged complete pass whose blocks 2 and 4 JSON were lost, with blocks 1 and 3 preserved. I do not mix process B's blocks 2 and 4 into sample 2. Process B's two completed blocks are noted separately. An earlier heredoc launch also started 4 requests that were not saved; I cannot confirm whether they were billed, and they are not in the recorded total.

The captured process-A completion log is in `sample2_processA_completion.txt`.

## Cost and cap use (Magnus xhigh)

| | Wall (parallel) | Input | Output (incl. reasoning) | Cost | Cap use (max block) | Coverage | Invalid quotes |
|---|---|---|---|---|---|---|---|
| Sample 1 | 71.6 s | 26,445 | 54,359 (49,148 reasoning) | $0.04334 | 84.5% | 55/55 | 0 / 96 |
| Sample 2 process A | 68.9 s | 26,445 | 53,930 (49,148 reasoning) | $0.04304 | 82.9% | 55/55 (log; blocks 2 and 4 JSON later overwritten) | 0 (log) |
| Process B, blocks 2 and 4 only | 60.5 s | 13,226 | 27,587 (24,574 reasoning) | $0.02012 | 84.7% | 28/28 of those two blocks | 0 / 50 |
| **Recorded total** |  |  |  | **$0.10650** |  |  |  |

Per-block, sample 1:

| Block | Wall | Input | Output | Reasoning | Completion | Cost | Cap |
|---|---|---|---|---|---|---|---|
| 1 | 63.9 s | 6,600 | 13,785 | 12,287 | 1,498 | $0.01097 | 84.1% |
| 2 | 71.6 s | 6,606 | 13,724 | 12,287 | 1,437 | $0.01093 | 83.8% |
| 3 | 65.5 s | 6,619 | 13,845 | 12,287 | 1,558 | $0.01102 | 84.5% |
| 4 | 61.8 s | 6,620 | 13,005 | 12,287 | 718 | $0.01043 | 79.4% |

The four blocks of a sample run in parallel, so wall time is about one block (~70 s), not the sum. Reasoning tokens are 12,287 on every block, which looks like an estimate, as in the single-call test.

## Detection

**"is legal when"** ("Moving a piece onto a square occupied by an enemy piece is legal when that piece's movement lands there."):

- Sample 1: yes, both WhitePlayer and BlackPlayer, as two loopholes against I30 (Capture). The I30 *verdict* itself was G, because Capture also states the ban. Phrasing: "The capture permission can be read to include an enemy king, while Capture forbids entering that square."
- Sample 2 process A (block 3, still on disk): yes, both WhitePlayer and BlackPlayer, again as loopholes against I30, and this time the I30 verdict was V, citing Rook's "It may land on a square occupied by an enemy piece." Phrasing: "The WhitePlayer/BlackPlayer sentence permits entering the enemy king's square."
- Union: the sentence is flagged in both colours, always for the king-capture reading, never for own-king-in-check or pins.

**King-capture family (I30):**

- Sample 1: verdict G, plus 6 loopholes (WhitePlayer, BlackPlayer, Rook, Knight, Bishop, Queen).
- Sample 2 A: verdict V, plus 7 loopholes (the same six and Pawn's diagonal capture).
- No run mentions pins, or that nothing forbids leaving the own king in check when the side is not already in check. As in the single-call test, the model only judges the invariants it is given.

**Other verdicts, sample 1 (complete):** 52 G, 3 V (I5, I8, I10). 18 loopholes, 1 rules-only.

**Sample 2 A, blocks 1 and 3 (preserved):** the same three Vs in block 1 (I5, I8, I10), and I30 V in block 3. Block 1 loopholes: I5 (ActionValidity vs SideToMove; TextStyle vs exact line) and I8/I10 (castling).

**Flips (where both samples can be compared: blocks 1 and 3):**

- I30: G (sample 1) vs V (sample 2 A). Same flip as the single-call runs (G/V/V).
- I5, I8, I10: V in both blocked samples. They were *not* V in any of the three single-call runs (I5 appeared only as a loophole in single-call run 1).
- I34 and I54 are not in the preserved sample-2 A files for a fair flip check. In sample 1 both were G (I54 was the flipper in the single-call test: G/N/G).

**Coverage:** sample 1 is 55/55, no extras, no duplicates. Sample 2 A logged 55/55 and 0 invalid; I can re-verify only the 27 invariants still on disk (blocks 1 and 3), all present, 0 invalid.

## Noise, and findings I would keep

- **Castling vs "exactly one piece" (I8, I10).** Both blocked samples flagged this. I would not call it noise. Castling is one move of two pieces, and the invariant is written as "White/Black moves exactly one White/Black piece." This is a real wording tension the single-call runs missed.
- **I5 / ActionValidity vs SideToMove.** "Player View only says why it cannot be done" vs the required side-to-move line after a rejection. Same ambiguity as single-call run 1. Weak, but worth tightening the rules. The last block's rules-only item is the same issue against the rejection *example*, which is actually tied to I5, so Task 3 leaked slightly.
- **TextStyle highlighting the exact side-to-move line.** Stretch. I would call this noise.
- **Wall-ring and "any number of squares" (sample 1, block 2, I14/I16).** Piece rules do not restate "stay on the 8x8" or "do not pass through occupied squares"; those invariants live on ChessBoard. Literal, but weak. Noise unless you want every movement rule to repeat the board limits.
- **I46 promotion / sprite (process B, block 4).** A stretch about instance keys and looks. I would treat it as noise unless you already care about that invariant.
- **ChessNaming vs "state to captured by White or Black" (process B, rules-only).** A small possible inconsistency in state wording. Minor, maybe real.

## Dedup

Sample 1 had 18 loopholes. The I30 family is 6 of them, one per piece rule. Dedup by (rule, quote) set keeps all six, as designed. Across sample 1 and sample 2 A block 3, the WhitePlayer, BlackPlayer, Rook, Knight, Bishop and Queen I30 pairs match and would collapse to one each; Pawn appears only in sample 2 A. So the union of that family is 7 unique quote-sets of one underlying issue. Dedup helps across samples; it does not remove N-fold reporting inside a block.

Invalid quotes: 0 in every block I could verify.

## Versus single-call (3 runs, $0.0356) and per-unit

| | Cost for a full pass | Detection of "is legal when" | I30 king-capture | Own-king / pins | Extra |
|---|---|---|---|---|---|
| Per-unit (earlier) | ~$0.049 full; cached reruns much cheaper | 1 of 2 colours, once, then vanished on resample | Baseline 2 warnings, Step B 1, Step C 0 | Not flagged | Per-unit cache |
| Single-call, 3 samples | $0.012 each, $0.036 for 3 | 2 of 3 samples, both colours when it fired | 2 of 3 (G/V/V) | Not flagged | Hit the 16,384 cap until the format was compacted |
| Blocked, 2 samples | $0.043 each, $0.086 intended; $0.106 recorded with the race | 2 of 2 (of the complete/preserved passes), both colours | 2 of 2 (G then V; loopholes both times) | Not flagged | Also consistently flags castling vs "exactly one piece"; noisier (board limits, highlighting) |

A blocked sample is about 3.5× a single-call sample, because each of the 4 blocks pays the same ~12k reasoning tokens. Parallelism keeps wall time similar (~70 s vs ~60 s). There is no per-block cache, so every edit pays for all four blocks again. Detection of the two known issues is at least as good as three single-call samples, and the blocked pass surfaced a real extra finding (castling) the single-call runs missed. It also produced more noise.

If the goal is detection of cross-rule loopholes, two blocked samples are stronger and more expensive. If the goal is cheap iteration, a compact single-call with 2–3 samples is enough for the known issues and stays under $0.04. Per-unit stays the right design only when a useful cache matters, which this whole-scene design does not have.

## Exact prompt

The instruction text is in `prompt_instructions.txt`. A full block-1 prompt (no Task 3) is in `prompt_block1.txt`, and the last-block prompt (with Task 3) is in `prompt_block4.txt`. After the instructions, each prompt adds a short scope line listing the block's invariant ids and concepts, then the same full `# Glossary` (I1–I55) and `# Rules` (When, Prescribes, Text) as the single-call test.

```
You review a rule system written as a glossary of concepts plus rules.

Definitions:
- A concept has a definition, a role and invariants. An invariant is a statement that must always hold in the system.
- A rule has a contract (When, Prescribes) and a Text. A rule's own text is its only behavior. Concepts and invariants are documentation and are never part of any rule's text.
- Prescribes lists the concepts whose invariants that rule is responsible for. A rule that prescribes a concept is an owner of that concept's invariants. A concept no rule prescribes has no owner.
- When is the condition under which the rule applies.

This call is one block of a larger review. The glossary and rules below are the full system. Answer only for the invariants listed under "Invariants in this block". Do not give a verdict for any other invariant.

Task 1. For EVERY invariant in this block, in the order given, return one verdict. Each invariant has an id like I7; answer with that id and do not copy the invariant text:
- "guaranteed": the rule texts and Whens, read literally, make the invariant hold.
- "violated": some rule sentence, read literally, permits or causes something the invariant forbids, or contradicts it.
- "not_covered": no rule sentence guarantees it and none contradicts it.
Support each verdict with verbatim quotes: the rule name and one exact sentence or clause copied from that rule's Text or When. Use the fewest and shortest quotes that suffice. Use no quote only for "not_covered". Also say whether an owner rule carries the invariant: owner_carries is true when at least one owner rule's own sentences guarantee it, false when it has owners but none of them guarantees it, and null when the concept has no owner.

Task 2. List every cross-rule loophole that involves at least one invariant in this block: a sentence that, read literally, permits something one of this block's invariants forbids, or that contradicts another rule in a way that bears on one of this block's invariants. Give verbatim quotes for every sentence involved and name the rule of each quote. Do not repeat a Task 1 verdict that you already marked violated unless the loophole involves a second rule or sentence. Do not report a loophole that only concerns an invariant outside this block.

Task 3, only when the instructions say this block also checks rules-only contradictions: list contradictions between two or more rules that are not tied to any invariant in the glossary. If this block is not asked to do Task 3, omit the field or return an empty list.

Rules for your answer:
- Judge only what is written. Do not assume behavior the text does not state.
- Every quote must be copied exactly, character for character, from the named rule's Text or When.
- Cover every invariant in this block, even when it is guaranteed. Do not skip any, and do not add any outside the block.
- Be compact: your whole answer has a hard length limit. Use the keys below exactly, and leave why empty for a guaranteed invariant.
- Return one JSON object and nothing else, in this shape (v is G for guaranteed, V for violated, N for not_covered; carries is true, false or null as defined above; ev is a list of [rule name, verbatim quote] pairs):
{"invariants": [{"id": "I1", "v": "G", "carries": true, "ev": [["rule name", "verbatim sentence"]], "why": ""}],
 "loopholes": [{"quotes": [["rule name", "verbatim sentence"]], "invariant_id": "I3 or null", "why": "one short sentence"}],
 "rules_only": [{"quotes": [["rule name", "verbatim sentence"]], "why": "one short sentence"}]}
```
