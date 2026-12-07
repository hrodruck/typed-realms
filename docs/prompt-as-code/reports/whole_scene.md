# Whole-scene check, 03_chess @ origin/develop 03d8377 (unmodified)

Script: /workspace/prompt-as-code/whole_scene_check.py. Full prompt: prompt.txt (25,245 chars, ~6.3k tokens). Instruction part below. Raw: run{1,2,3}.raw.txt / .json / .meta.json.

## Instruction text (exact)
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

After the instructions come '# Glossary' (29 concepts, definition, role, invariants numbered I1..I55) and '# Rules' (30 rules: When, Prescribes, Text).

## Results (Magnus xhigh, 3 independent samples, no cache)
| run | wall | input | output (incl. reasoning) | cost | invalid quotes | answered |
|---|---|---|---|---|---|---|
| 1 | 56.4 s | 6,321 | 15,755 | $0.01229 | 0 / 71 | 55/55 |
| 2 | 60.6 s | 6,321 | 15,882 | $0.01238 | 0 / 76 | 55/55 |
| 3 | 61.3 s | 6,321 | 15,079 | $0.01090 | 0 / 73 | 55/55 |
Completion cap is 16,384 (model max); runs used 92-97% of it. Earlier attempts truncated at 8,192 (3 runs, $0.0199) and at 16,384 with a verbose format (1 run, $0.0127): in attempt0-truncated-8192/ and attempt1-truncated-16384/. Total spend $0.068.

- 'is legal when' sentence: run1 no; run2 yes (WhitePlayer and BlackPlayer, separate entries); run3 yes (both, one merged entry). Always for 'enemy piece may include the king' (invariant I30), never for own-king-in-check/pins.
- Capture/king (I30): run1 G, run2 V, run3 V.
- Verdict flips: I30 (G/V/V), I54 (G/N/G); owner_carries flip: I34 (T/F/F).
- Nothing mentions pins or a missing 'no move leaves own king in check' rule.
- Per-unit comparison: baseline 2 warnings, Step B 1, Step C 0. Whole-scene: 0/2/1 loophole groups of the king-capture family plus 2/0/0 weak noise loopholes.
