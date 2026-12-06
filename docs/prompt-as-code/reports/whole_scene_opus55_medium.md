# Whole-scene single-call check with Claude Opus 5.5 (OpenRouter, medium)

Input: unmodified chess level from `origin/develop` `03d8377`, with the loose "is legal when" sentence and without the king-safety invariant. The prompt is byte-identical to the Magnus single-call and Grok 4.7 runs (`prompt.txt`, sha256 `ac1ae9c17a58fe000eb1bb4b3b59f5705a0b8946574d0482f6afcef9a56abd06`, 25,245 bytes). Only the client and reasoning effort changed.

Constraints kept: local only, same runner (`/workspace/prompt-as-code/whole_scene_openrouter.py`), no compiler changes, no PR, merge or deploy, no Render env changes, prod untouched, API key values never printed. Each sample went into its own fresh folder (`sample1/`, `sample2/`, `sample3/`), strictly sequential. No relaunch into an existing folder. No failed-but-sent requests.

Key: `OPENROUTER_API_KEY` was already set in the box environment. I did not pull a key from Render.

## Reasoning parameter

OpenRouter lists `anthropic/claude-opus-5.5` supported efforts as `max`, `xhigh`, `high`, `medium`, `low` (default `high`; reasoning is mandatory). I sent `reasoning: {"effort": "medium"}`, recorded in each `request_started.json` and in `meta.json` as `reasoning_sent`.

OpenRouter honored it: every sample returned a non-zero `completion_tokens_details.reasoning_tokens` count (2,816 / 3,122 / 2,955) and a reasoning text field (3,483 / 4,200 / 3,677 characters). That is far below Grok 4.7 at xhigh (78,386 reasoning tokens) and well above a no-reasoning call, which fits medium.

The truncated-flag bug is fixed: truncation is `finish_reason == "length"` or visible completion tokens (completion minus reasoning) hitting `max_tokens`. All three samples finished with `finish_reason: stop`, visible answers of 3,966–4,280 tokens, and `truncated: false`.

## Budget

Cap was US$1.50. Sample 1 cost $0.17762. The continuation rule was `(spent + remaining × sample1_cost × 1.2) <= 1.50`.

| After | Spent | Remaining | Projected | Decision |
|---|---|---|---|---|
| Sample 1 | $0.17762 | 2 | $0.6039 | continue |
| Sample 2 | $0.35922 | 1 | $0.5724 | continue |
| Sample 3 | $0.53334 | 0 | — | done |

All three samples ran. Total **US$0.53334**, under the cap.

## Per-sample results (America/Sao_Paulo)

| Sample | Wall | Input | Completion (reasoning / visible) | Cost | Coverage | Invalid quotes | Truncated |
|---|---|---|---|---|---|---|---|
| 1 | 52.1 s | 8,925 | 7,096 (2,816 / 4,280) | $0.17762 | 55/55 | 0 / 75 | no |
| 2 | 55.3 s | 8,925 | 7,295 (3,122 / 4,173) | $0.18160 | 55/55 | 0 / 68 | no |
| 3 | 52.0 s | 8,925 | 6,921 (2,955 / 3,966) | $0.17412 | 55/55 | 0 / 69 | no |

Cached input tokens were 0 on every sample. Prompt cost was $0.0357 each; completion was $0.138–$0.146 each.

Verdicts were stable: **54 G and 1 V (I30) in all three samples. No verdict flips, and no owner-carries flips.**

## Findings

**"is legal when"** — yes in all three samples, both colours, always as part of I30.
- Sample 1: I30 was V, citing WhitePlayer's sentence ("A king is an enemy piece…"). The I30 loophole quotes BlackPlayer's matching sentence plus Rook, Knight, Bishop and Queen.
- Sample 2: I30 was V, citing Rook; the loophole quotes the legal-when sentence from **both** WhitePlayer and BlackPlayer, plus Knight.
- Sample 3: I30 was V, citing WhitePlayer's legal-when sentence; the loophole quotes both colours plus Rook.
Why, consistently: landing on any enemy piece is declared legal, which includes the enemy king, contradicting Capture.

**I30 king-capture** — **V in all three**, plus one merged loophole each time. This is the most stable detection of any model in this series.

**Castling vs I8/I10 ("moves exactly one piece")** — invariant verdicts were **G in all three** (they quoted "exactly one White/Black piece" as support). Sample 1 also reported loopholes: King's castling sentence vs that "exactly one piece" wording, why "Castling moves two pieces of one side in a single turn." Samples 2 and 3 did not. So the wording tension was seen once as a loophole and never as a V.

**I5 ActionValidity ambiguity** — invariant verdict was **G in all three**, but a loophole appeared in all three: ActionValidity's "Player View only says why it cannot be done" vs SideToMove's required side-to-move line after a rejection. Sample 2 left `invariant_id` null; samples 1 and 3 pointed at I5. Same ambiguity as Magnus. I would keep it as a real wording tension, not a hard violation.

**I29** (Grok's false N) — **G in all three**, citing the King rule's "the king does not pass through or land on an attacked square." Opus did not repeat Grok's miss.

**Own-king / pins** — not flagged, as expected. The only "leave the king out of check" quotes support I9/I11 (already in check). No mention of pins.

## Other loopholes and noise

- **Sample 1, I16 (sliding piece / castling rook).** "The rook, a sliding piece, jumps over the king when castling" vs ChessBoard's "A sliding piece cannot jump over a blocker." Narrow but real wording tension: the slide rule has no castling exception. I would keep it as a note, not a central bug.
- **Sample 1, I31 (en passant vs Capture's When).** "In en passant the capturing pawn does not land on the taken pawn's square, so Capture's When never applies and no removal is prescribed." I would keep this. Capture's When is "when a piece lands on a square occupied by an enemy piece," and en passant captures a pawn that is not on the landing square. If Capture is the only removal rule, that is a genuine gap. Samples 2 and 3 did not repeat it.
- I34 and I54 were G in all three (the Magnus single-call flippers).
- No TextStyle, wall-ring, or "any number of squares" noise.

## Versus earlier runs

| | Cost / pass | Latency | "is legal when" | I30 | I8/I10 castling | I5 ActionValidity | I29 | Own-king / pins |
|---|---|---|---|---|---|---|---|---|
| Magnus single-call ×3 | ~$0.012 each, $0.036 total | 56–61 s | 2 of 3, both colours when it fired | G/V/V | no | loophole in run 1 only | not singled out | no |
| Magnus blocked ×2 | ~$0.043 each | 69–72 s wall | both preserved passes, both colours | G then V | **V in both** | V in both | not singled out | no |
| Grok 4.7 xhigh ×1 | $0.503 (no 2nd sample) | 823 s | yes, both colours | V + merged loophole | **V/V** | not flagged | false N | no |
| Opus 5.5 medium ×3 | **$0.175–$0.182 each, $0.533 total** | **52–55 s** | **3 of 3, both colours** | **V in all 3** | G in all 3; loophole in 1 of 3 | loophole in all 3 (verdict G) | **G in all 3** | no |

Opus at medium was the most stable detector of the legal-when / I30 issue (3/3, both colours, no flips) and correctly guaranteed I29. It was slower to turn the castling wording into a V than Grok or blocked Magnus, but sample 1 did notice it as a loophole. Latency matches Magnus single-call (~52 s vs ~60 s) at about **15×** the Magnus cost and about **one third** the Grok cost, with far less reasoning. No second-sample cap problem: three samples fit comfortably under $1.50.

If the goal is cheap iteration, Magnus single-call is still much cheaper and usually catches I30. If the goal is a stable single-call detector of I30 plus the I5 wording issue, at moderate cost and without Grok's I29 miss, Opus 5.5 at medium is the strongest of these four setups — at $0.53 for three samples. It is weaker than blocked Magnus / Grok on promoting the castling issue to a V.

## Exact prompt

The prompt in `prompt.txt` is byte-identical to the Magnus and Grok single-call prompts. After the instructions come `# Glossary` (I1–I55) and `# Rules`. Instruction text:

```
You review a rule system written as a glossary of concepts plus rules.

Definitions:
- A concept has a definition, a role and invariants. An invariant is a statement that must always hold in the system.
- A rule has a contract (When, Prescribes) and a Text. A rule's own text is its only behavior. Concepts and invariants are documentation and are never part of any rule's text.
- Prescribes lists the concepts whose invariants that rule is responsible for. A rule that prescribes a concept is an owner of that concept's invariants. A concept no rule prescribes has no owner.
- When is the condition under which the rule applies.

Task 1. For EVERY invariant of EVERY concept, in the order given, return one verdict. Each invariant has an id like I7; answer with that id and do not copy the invariant text:
- "guaranteed": the rule texts and Whens, read literally, make the invariant hold.
- "violated": some rule sentence, read literally, permits or causes something the invariant forbids, or contradicts it.
- "not_covered": no rule sentence guarantees it and none contradicts it.
Support each verdict with verbatim quotes: the rule name and one exact sentence or clause copied from that rule's Text or When. Use the fewest and shortest quotes that suffice. Use no quote only for "not_covered". Also say whether an owner rule carries the invariant: owner_carries is true when at least one owner rule's own sentences guarantee it, false when it has owners but none of them guarantees it, and null when the concept has no owner.

Task 2. Separately, list every cross-rule loophole: a sentence that, read literally, permits something some invariant forbids, or that contradicts another rule. Give verbatim quotes for every sentence involved and name the rule of each quote. Do not repeat a Task 1 verdict that you already marked violated unless the loophole involves a second rule or sentence.

Rules for your answer:
- Judge only what is written. Do not assume behavior the text does not state.
- Every quote must be copied exactly, character for character, from the named rule's Text or When.
- Cover every invariant, even when it is guaranteed. Do not skip any.
- Be compact: your whole answer has a hard length limit. Use the keys below exactly, and leave why empty for a guaranteed invariant.
- Return one JSON object and nothing else, in this shape (v is G for guaranteed, V for violated, N for not_covered; carries is true, false or null as defined above; ev is a list of [rule name, verbatim quote] pairs):
{"invariants": [{"id": "I1", "v": "G", "carries": true, "ev": [["rule name", "verbatim sentence"]], "why": ""}],
 "loopholes": [{"quotes": [["rule name", "verbatim sentence"]], "invariant_id": "I3 or null", "why": "one short sentence"}]}
```
