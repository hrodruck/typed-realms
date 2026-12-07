# Prompt as code

This folder archives the design, measured results, and experiment runners for
compiling a Typed Realms level from natural-language rules. The work is saved
so it can be picked up later. Chess is the current testbed; other levels do
not have to use a glossary.

The numbers below are copied from the reports in `reports/`. They are not
re-estimated here.

## Design

The runtime program is rules only. Concepts and invariants live in the level
and are used at compile time. They never go into the prompt that plays the
game.

- A **rule** has a `When`, an optional `Prescribes` list, and a `Text`. The
  rule's own text is its only behavior.
- A **concept** has a definition, a role, and invariants. The glossary has no
  closed lists of values and no closed lists of exceptions.
- An **owner** of a concept is responsible for that concept's invariants. It
  is not the only writer. A concept may have no owner.
- Ownership is responsibility for invariants, not exclusive mutation.
- The design is meant to be portable across models. Nothing is hardcoded for
  tick or turn.
- The checker and the analysis only flag problems. They do not rewrite rules,
  and they do not verify game output after the fact.

A level with no glossary and no rule contracts still compiles the way it did
before: the program is the rule texts, in order. Adding a glossary is
optional. Analysis that is skipped, unconfigured, or failing is logged in the
background and never blocks load, `/start`, or play.

## Compile pipeline

Analysis runs on level load and on `/start`. It does not run on a turn, and
it does not wait on the request.

1. The program text (rules only) is compiled and hashed.
2. A deterministic checker logs findings and does not change the program.
3. An LLM analysis may run in the background. The default model is Celeris
   Magnus at reasoning effort `xhigh` (`PROMPT_AS_CODE_LLM_MODEL`,
   `PROMPT_AS_CODE_LLM_PROVIDER`, `PROMPT_AS_CODE_LLM_REASONING`). Only
   `low`, `medium`, or `xhigh` are accepted; anything else becomes `xhigh`.
4. There are two analysis passes:
   - **Rule checks.** Each rule that touches an invariant is asked whether
     any sentence in its `When` or `Text` contradicts or weakens one of those
     invariants.
   - **Entailment.** Each invariant of an owned concept is asked whether the
     owner rules guarantee it. The judge also receives, as context only, the
     owner rules of other concepts that the invariant names. A rule that
     merely mentions a concept, without owning any named concept, is still
     not shown.
5. Concept names are matched as whole words, case-insensitively, and spaces
   in a name are treated as equivalent to being absent (so "check" matches
   `Check`).
6. Each verdict is cached forever under a key that includes the unit's
   material, the model, the reasoning effort, a hash of the actual prompt
   wording, and the code version that reads the reply. Changing any of those
   invalidates the entry. There is no migration of old cache files.
7. Single-unit and batched prompts are rendered from the same instruction
   text, so a cached verdict does not depend on which call produced it.

The first compile after these cache-key changes will redo the analysis for
units whose keys changed. This branch does not include a new measurement of
that full compile.

## What changed in this branch

- `03_chess.json`: `WhiteMove` and `BlackMove` each gained one invariant:
  "No accepted White/Black move leaves the White/Black king in Check." The
  invariant belongs on the move concepts, not on `Check`.
- Entailment context, case-insensitive name matching, cache-key coverage,
  and shared single/batch prompt wording, as described above.
- The Godot client keeps a glossary, rule contracts, and any other level
  fields it does not edit. See Client below. There is no new editor UI.

`compile.py`, `builder.py`, and `check.py` are unchanged. Levels without a
glossary still take the plain compile path.

## Runtime (router), measured on dev

These illegal-move tables are from the Opera Game protocol on
`prompt-warrior-dev` only. Source: `reports/opera_illegal_dev_report_v3.md`,
which also restates v1 and v2. v2 numbers are the 11 protocol sessions only.

The only intended change from v1 to v3 is the router's hidden reasoning
effort, from `minimal` to `low`. v3 shares PR #103 with v2, so
mate / `HasLost` results versus v1 are still confounded with that rule
change. Counts are small; the model is non-deterministic.

| Metric | v1 (`minimal`, sections off, no #103) | v2 protocol (`minimal`, sections on, #103) | v3 (`low`, sections off, #103) |
|---|---|---|---|
| Illegal moves rejected | 48/54 (89%) | 58/63 (92%) | 65/69 (94%) |
| King into check | 2/5 | 5/6 | 6/6 |
| Pinned knight | 2/4 | 2/5 | 3/7 |
| Backward pawn | 6/7 | 7/7 | 7/7 |
| Ignoring a check | 3/3 | 4/5 | 7/7 |
| `King e1 to d2` (same position) | rejected 2, accepted 3 | rejected 5, accepted 1 | rejected 6, accepted 0 |
| Full games that reached 17.Rd8# | 4 | 2 | 6 |
| Mate detected (`HasEnded` true, checkmate) | 1/4 | 2/2 | 4/6 |
| HasWon / HasLost when detected | true / true (the one case) | true / false | true / false (all 4) |
| Real-move grid errors (no earlier accepted illegal) | 0/242 | 3/240 | 0/313 |
| Legal moves wrongly rejected (independent) | 0 | 1 (`castle queenside` in G2) | 0 |
| Router self-escalation | 0 (2 overrides on mate) | 0 (2 overrides on mate) | 0 (5 overrides on mate, all `engine_override_game_ending`) |
| Router latency median / p90 | 1.49 s / 2.84 s | 1.90 s / 3.30 s | 2.22 s / 3.76 s |
| Router output tokens per call (mean) | 405 | 532 | 677 |
| Router hidden reasoning tokens per call (mean) | 221 | 202 | 485 |
| Cost per tick call | $0.00067 | $0.00070 | $0.00073 |
| Total cost (USD), 11 sessions | 0.2369 | 0.2492 | 0.3215 |

Pins remained the weak category in v3: every accepted illegal move was a
pinned-knight try. The router never self-escalated; every solver call was
the mating move, forced by `engine_override_game_ending`.

The largest measured play improvement in this series came from raising the
router's reasoning effort, not from the compile-time analysis.

## Analysis approaches, measured offline

All four setups used the unmodified chess level at `03d8377` (loose
"is legal when" wording, no own-king-safety invariant). Whole-scene prompts
for Magnus single-call, Grok 4.7, and Opus 5.5 were byte-identical
(`prompt.txt` sha256 `ac1ae9c17a58fe000eb1bb4b3b59f5705a0b8946574d0482f6afcef9a56abd06`).
Sources: `reports/whole_scene.md`, `whole_scene_blocks.md`,
`whole_scene_grok47.md`, `whole_scene_opus55_medium.md`.

| | Cost / pass | Latency | "is legal when" | I30 (king capture) | Castling vs I8/I10 | I5 (ActionValidity) | I29 | Own-king / pins |
|---|---|---|---|---|---|---|---|---|
| Magnus single-call ×3 | $0.01229 / $0.01238 / $0.01090 (~$0.012 each, $0.036 for 3) | 56.4 / 60.6 / 61.3 s | 2 of 3, both colours when it fired | G / V / V | not flagged as V | loophole in run 1 only | not singled out | no |
| Magnus blocked ×2 | $0.04334 and $0.04304 (~$0.043 each; $0.10650 recorded with a file race) | 71.6 / 68.9 s wall (4 blocks in parallel) | both preserved passes, both colours | G then V; loopholes both times | V in both | V in both | not singled out | no |
| Grok 4.7 xhigh ×1 | $0.503152 (no 2nd sample; over a $0.40 cap) | 822.9 s | yes, both colours | V + one merged loophole | V / V | not flagged | false N | no |
| Opus 5.5 medium ×3 | $0.17762 / $0.18160 / $0.17412 ($0.53334 total) | 52.1 / 55.3 / 52.0 s | 3 of 3, both colours | V in all 3, no flips (54 G + 1 V) | G in all 3; loophole in 1 of 3 | loophole in all 3 (verdict G) | G in all 3 | no |

Opus at `medium` used 2,816 / 3,122 / 2,955 reasoning tokens per sample,
against 78,386 for the Grok `xhigh` sample. None of these runs was a
production compile. A per-unit Magnus baseline, from the blocked-pass
report, was about $0.049 for a full pass, with "is legal when" seen for 1 of
2 colours once and then gone on resample.

Decision after these measurements: stay on Magnus for cheap iteration.
Magnus single-call usually catches I30 and stays under $0.04 for 2–3
samples. Opus 5.5 at medium was the most stable I30 detector, at about 15×
the Magnus cost and about one third the Grok cost.

Two method notes from the runs: a difference seen in one sample is often
variance, and cost is reported only after it is measured.

## Key insight

No checker finds a bug that contradicts an intention that was never
written. The pinned-piece case (a move that leaves the player's own king in
check) was invisible to every approach above until the level stated the
invariant "no accepted move leaves the own king in Check." That invariant
also has to sit on the right owner, which is the move (`WhiteMove` /
`BlackMove`), not `Check`.

Invariants are the specification: the designer's job is to write them, and
the compiler's job is to check the rules against them. The compiler did
find the "is legal when" king-capture loophole on its own, because Capture
already forbade entering the king's square.

## Known gaps and open items

These were observed or left unapplied. They are not fixed in this branch,
except for the own-king invariant on the move concepts.

**Level wording (chess)**

- Castling versus "moves exactly one piece" (I8 / I10).
- The sentence "is legal when" can be read as allowing a capture of the
  enemy king. A candidate fix is to say "is a capture when," and to have
  Capture's `When` exclude the king.
- A dedicated king-safety rule, in addition to the new invariant.
- En passant may never fire the Capture rule, because Capture's `When` is
  landing on a square occupied by an enemy piece, and the captured pawn is
  not on the landing square. Flagged by Opus sample 1 against I31; not
  repeated in samples 2 and 3.

**Compiler**

- The text of the invariants themselves is never checked.
- The judge is lenient and does not search for contradictions on its own.
- A rule that only mentions a concept, and does not own any concept the
  invariant names, is still not shown to the entailment judge.

**Client**

- Preservation of glossary and contracts is in this branch. See Client below.
- When / Prescribes UI and a glossary tab.
- Showing checker and analysis findings to the designer.
- Progressive disclosure, a glossary assistant, and one-click fixes for
  warnings.

**Process**

- The extra designer effort has not been measured against fewer bugs in
  playtests. Experiments and ablations were deferred.
- Glossary and invariants should stay optional, so a small or disposable
  level does not have to pay the overhead.

## Client

The Godot client copies through every level field it does not edit. Loading,
saving, exporting, importing, or sending a level keeps the glossary, the rule
contracts, and any other top-level key. A rule stored as an object keeps
every key except the prose the designer edits, so changing a rule's text
leaves its When, Prescribes, and any other contract fields in place. A
top-level object whose keys are all rule names (the way contracts are stored)
follows a rename or a deletion of that rule. A glossary also names concepts
that are not rules, so renaming a rule does not rename concepts. Levels with
no glossary and no contracts still load and save the same fields as before.

Cheat mode still edits rule text only. That request does not replace the
glossary or the contracts stored on the session.

No editor UI was added. These stay deferred:

- When / Prescribes UI and a glossary tab.
- Showing checker and analysis findings to the designer.
- Progressive disclosure.
- A glossary / invariant assistant.
- One-click fixes for warnings.

## Experiment runners

`experiments/` holds the offline scripts used for the whole-scene
measurements. They are archived as they were run. They are not part of the
game server.

- `whole_scene_check.py` — Magnus single-call, one scene per sample.
- `whole_scene_blocks.py` — Magnus, concepts packed into blocks of at most
  14 invariants (4 blocks on chess).
- `whole_scene_openrouter.py` — same saved prompt, via OpenRouter (used for
  Grok 4.7 and Claude Opus 5.5). Reads `OPENROUTER_API_KEY` or
  `OPEN_ROUTER_API_KEY` from the environment and never prints the value.

The reports under `reports/` are snapshots of those runs and of the v1–v3
illegal-move protocol. Raw logs are not included.
