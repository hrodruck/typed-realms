# Whole-scene single-call check with Grok 4.7 (OpenRouter)

Input: unmodified chess level from `origin/develop` `03d8377`, with the loose "is legal when" sentence and without the king-safety invariant. The prompt is byte-identical to the three Magnus single-call runs (`prompt.txt`, sha256 `ac1ae9c17a58fe000eb1bb4b3b59f5705a0b8946574d0482f6afcef9a56abd06`, 25,245 bytes). Only the client changed.

Constraints kept: local script only (`/workspace/prompt-as-code/whole_scene_openrouter.py`), no compiler changes, no PR, merge or deploy, no Render env changes, prod untouched, API key values never printed.

Key: `OPENROUTER_API_KEY` was already set in the box environment (same discovery style as `CELERIS_API_KEY`). I did not pull a key from Render or anywhere else.

Model and reasoning: OpenRouter chat completions, `x-ai/grok-4.7`. OpenRouter lists this model's supported efforts as `xhigh`, `high`, `medium`, `low` (default `high`). I sent the highest: `reasoning: {"effort": "xhigh"}`. `max_tokens` was 65,536.

## Spend cap: sample 2 was not run

Sample 1 cost **US$0.503152**, taken from OpenRouter's `usage.cost` (and the same figure in `cost_details.upstream_inference_cost`). That already exceeds the hard cap of US$0.40, so I stopped and did not start sample 2. There was no second launch and no parallel copy.

Because there is only one Grok sample, I cannot report verdict flips between two Grok samples.

## Sample 1

| | |
|---|---|
| Wall | 822.9 s (about 13.7 min, America/Sao_Paulo) |
| Input tokens | 7,211 (1,152 of them cached) |
| Completion tokens | 81,743, of which **78,386 reasoning** and about 3,357 visible answer tokens |
| Total tokens | 88,954 |
| Cost (OpenRouter) | $0.503152 (prompt $0.012694 + completion $0.490458) |
| HTTP | 200, `finish_reason: stop` |
| Coverage | **55/55**, no extras, no duplicates |
| Invalid quotes | **0 / 82** (every quote appears verbatim in the named rule's When or Text) |
| Truncation | Not truncated. `finish_reason` is `stop`, the JSON is complete, and the visible answer is well under 65,536. The script's `truncated: true` flag was a bug: it compared total completion tokens, which include reasoning, against `max_tokens`. |

Artifacts are in `sample1/` only, a fresh folder. `sample1/request_started.json` was written before the HTTP call left.

Verdicts: 51 G, 3 V (I8, I10, I30), 1 N (I29). Three loopholes, all tied to those Vs.

## Findings

**"is legal when"** — yes, both White and Black.
- I30 was **V**, citing WhitePlayer: "Moving a piece onto a square occupied by an enemy piece is legal when that piece's movement lands there." Why: "A king is an enemy piece, so this permits entering the king's square."
- The I30 loophole quotes the same sentence from **WhitePlayer and BlackPlayer**, plus Pawn, Rook, Knight, Bishop and Queen, against Capture's two ban sentences. Why: "Those sentences allow landing on any enemy piece, including the king, which Capture forbids."

**I30 king-capture** — flagged, as a V plus that one merged loophole. Same family as Magnus, but grouped instead of repeated once per piece rule.

**Castling vs "moves exactly one piece" (I8 / I10)** — both **V**. Evidence: King's "When castling, the king shifts 2 toward the rook, and the rook jumps to the other side of the king." Why: "Castling also moves the rook, so White/Black moves two pieces." Matching loopholes cite WhitePlayer and BlackPlayer's "exactly one White/Black piece" sentences. I would keep this; it is a real wording tension.

**I5 ActionValidity ambiguity** — not flagged. I5 was G, citing SideToMove's required last line. There is no loophole against ActionValidity's "Player View only says why it cannot be done."

**Own-king / pins** — not flagged, as expected. The only "leave the king out of check" quotes are support for I9 and I11 (the existing "if already in check" invariants). No mention of pins, and no notice that nothing forbids leaving the own king in check when the side is not already in check.

**I29** (King: "When castling, the king does not pass through or land on an attacked square.") was **N**, `carries: false`. Why: "Castling is allowed if the king avoids attacked squares; that does not forbid castling through one." I judge this as a confused miss, not a real gap. The King rule, which owns the invariant, already says "the king does not pass through or land on an attacked square." I'd treat the N as noise.

I34 and I54, which flipped in the Magnus single-call runs, were both G here.

**Noise:** I29 as above. The I30 and I8/I10 items are not noise. This sample did not produce the TextStyle, wall-ring, or "any number of squares" loopholes that showed up in the blocked Magnus pass.

## Versus Magnus

| | Cost / pass | Latency | "is legal when" | I30 | I8/I10 castling | I5 ActionValidity | Own-king / pins |
|---|---|---|---|---|---|---|---|
| Magnus single-call, 3 samples | about $0.012 each, $0.036 total | 56–61 s | 2 of 3, both colours when it fired | G / V / V | not flagged | loophole in run 1 only (not a V) | no |
| Magnus blocked, 2 samples | about $0.043 each ($0.106 recorded with a file race) | 69–72 s wall (4 blocks in parallel) | both preserved passes, both colours | G then V, loopholes both times | V in both | V in both | no |
| Grok 4.7 single-call, 1 sample | **$0.503** (cap exceeded; no 2nd sample) | **823 s** | yes, both colours, as I30 V + loophole | V + one merged loophole | V / V | not flagged | no |

On this one sample, Grok 4.7 matched the stronger Magnus blocked findings on the two main issues (legal-when / I30, and castling), in a single call, with fewer and better-grouped loopholes and almost no extra noise. It missed the I5 ambiguity that both blocked Magnus samples marked V. It is about 40× a Magnus single-call in cost and about 14× in latency, almost all of that in 78k reasoning tokens at xhigh. A second Grok sample at the same size would have been another ~$0.50, well over the $0.40 cap.

If the goal is cheap iteration, Magnus single-call (2–3 samples, under $0.04) still covers I30 most of the time and is much cheaper. If the goal is also catching the castling wording, both the blocked Magnus pass and this Grok sample found it; the blocked Magnus pass did that for about $0.086 intended, with more noise. I do not have a second Grok sample to test whether Grok's I8/I10 and I30 verdicts are stable.

## Exact prompt

The prompt in `prompt.txt` is byte-identical to the Magnus single-call prompt. After the instructions come `# Glossary` (29 concepts, definition, role, invariants numbered I1–I55) and `# Rules` (30 rules: When, Prescribes, Text). Instruction text:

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
