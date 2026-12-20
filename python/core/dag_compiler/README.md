# Behavior DAG compiler (offline)

Standalone CLI that compiles and refactors a Typed Realms level's free-text
`Behaviors` (`dict[str, str]`) through a repeatable **compile → fix** cycle.
It is an authoring tool. It does not change the runtime game engine.

Requires `CELERIS_API_KEY`. Calls use SSE streaming, `max_tokens` 16384, and a
default 300s timeout so `celeris-1-magnus` `xhigh` compile/fix requests can finish.

## Usage

From `python/`:

```bash
# Default: 3 compile → fix cycles, write levels/<stem>_dag.json, stop early if clean
uv run python -m core.dag_compiler levels/98_magic_template.json

# Save per-cycle compile JSON, fix JSON, diffs, and summary.json
uv run python -m core.dag_compiler levels/98_magic_template.json --cycles 3 --report-dir reports/magic

# Compile + semantic lint only; do not rewrite Behaviors
uv run python -m core.dag_compiler levels/98_magic_template.json --lint-only --report-dir reports/magic-lint

# Non-destructive custom output path
uv run python -m core.dag_compiler levels/98_magic_template.json -o out/magic_dag.json

# Overwrite the input only when asked; keep going after a clean compile
uv run python -m core.dag_compiler levels/98_magic_template.json --in-place --no-early-stop

# Model / effort / timeout overrides
uv run python -m core.dag_compiler levels/98_magic_template.json \
  --model celeris-1-magnus --reasoning-effort xhigh --timeout 300
```

The CLI prints a cycle-by-cycle table of rule counts, warnings by kind, edges,
cycles, max blast radius, latency, tokens, and `cost_usd`.
