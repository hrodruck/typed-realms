[![Tests](https://github.com/hrodruck/typed-realms/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/hrodruck/typed-realms/actions/workflows/tests.yml?query=branch%3Amain)

# Typed Realms

Typed Realms is an engine for LLM-driven persistent text-and-grid worlds, authored by typing.

**Prompt Warrior** is the game built on it — a playable demo at [https://www.rodmel.me/prompt-warrior](https://www.rodmel.me/prompt-warrior). You type natural-language commands; a FastAPI server asks a language model to advance the world; a thin Godot 4 client renders the grid, the narrative, and generated sprites.

## Local setup

You need [uv](https://docs.astral.sh/uv/) (Python 3.11+) and [Godot 4.5+](https://godotengine.org/).

1. Copy `python/.env.example` to `python/.env` and fill in the keys for the provider you want. `LLM_PROVIDER` defaults to `anthropic` (`ANTHROPIC_API_KEY`). Other options are `xai`, `mercury`, `openrouter`, `celeris`, and `cerebras`. Sprite generation uses `IMG_API_KEY` (Grok Imagine) or `FAL_API_KEY`.
2. Install dependencies and start the server:

   ```powershell
   cd python
   uv sync
   uv run uvicorn core.main:app --port 8765
   ```

3. Set the environment variable `GODOT_ENV=development` so the client talks to `http://127.0.0.1:8765`, then open `thin_godot/project.godot` in Godot 4.5+.

The client creates a session on startup. Type commands in the bottom input and press Enter. Hosting notes are in `python/DEPLOY.md`. The client/server render contract is in `docs/RENDER_STATE.md`.

## Repository layout

- `thin_godot/` — Godot 4 client (rendering and input only)
- `python/` — FastAPI game engine, LLM clients, sprite generation, levels, and tests
- `docs/` — render-state contract and level-assistant notes

## Offline Behavior DAG compiler

Authoring-only CLI. It compiles and refactors a level's free-text `Behaviors` and does not change the runtime engine. From `python/`:

```bash
uv run python -m core.dag_compiler levels/98_magic_template.json
uv run python -m core.dag_compiler levels/98_magic_template.json --lint-only
uv run python -m core.dag_compiler levels/98_magic_template.json --cycles 3 --report-dir reports/magic
uv run python -m core.dag_compiler levels/98_magic_template.json -o out/magic_dag.json
```

See `python/core/dag_compiler/README.md` for the full flag list.

This project is licensed under the MIT License. Third-party font licenses are listed in `THIRD_PARTY.md`.
