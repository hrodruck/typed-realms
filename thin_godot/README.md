# Thin Godot Frontend (Phase 3 — Initial Working Cut)

Minimal I/O + rendering Godot 4.5+ client for Prompt Warrior.

**Core principles**:
- Zero game logic, zero prompts, zero LLM code.
- Communicates only via the public contract defined in `docs/RENDER_STATE.md` (v0.9).
- The thin client must never see raw LLM output or special meta commands.

## Current Status (Tier 1 Complete)

- Fully functional command loop against the real Python backend (real LLM supported).
- Layout now closely follows the original client structure and offsets (Grid on left, Narrative, InputBuffer + Recompute, right-side panels, Thinking label).
- Uses composed scenes (GridPanel, NarrativePanel) + BackendClient as Autoload.
- Real sprite-based grid renderer (64px low-res sprites fetched from Python, z-ordered compositing with colored fallbacks while loading).
- Typewriter effect on narrative.
- Hover preview fetches and displays 256px high-res sprites for objects under cursor.
- Full sprite / image pipeline delivered: dynamic visual updates (e.g. creature death produces correct corpse sprite + hover text), cache invalidation on `sprite_description` change, proactive + synthesized fetches, and strict separation that eliminated meta-object 404 spam.
- All major client-side sprite bugs resolved. Image phase complete (debug probes removed).

## Running

1. Start the Python backend (recommended: no `--reload` while iterating with Godot):
   ```powershell
   cd python
   uv run uvicorn core.main:app --port 8765
   ```

   The turn loop LLM is selectable via `LLM_PROVIDER` (default **anthropic** / Claude Sonnet 5 via `ANTHROPIC_API_KEY`; also `xai` or `mercury` — see `python/.env.example`). Level-editor / cheat-mode moderation always uses `MERCURY_API_KEY`.

   Optional: override the starting level (default is `level_fountain_v2`) via env var before launching uvicorn:
   ```powershell
   $env:STARTING_LEVEL="level_chess_v2"
   uv run uvicorn core.main:app --port 8765
   ```

2. Open `thin_godot/project.godot` in Godot 4.5+.

3. The client will automatically create a session, start the game, and let you type commands.

## Controls

- Type in the bottom text area and press Enter.
- **Recompute** button re-runs the last command from backup (same as headless).
- The big left panel is the map (real 64px sprites composited with z-ordering; colored fallbacks while loading or on error).
- The right panel is the hover preview (256px high-res sprites fetched on demand for objects under the cursor).

## Polish & Next

Sprite / image pipeline (backend + full thin client consumption including dynamic state changes) is complete and stable. Remaining work focuses on visual polish and hover text priority tuning.

## Production / Hosted Deployment

For the static client hosted at https://www.rodmel.me/godot/index.html the production values are baked into the source:

- backend_url = "https://prompt-warrior-2.onrender.com"
- game_client_token (sent as `X-Game-Token` header on every request)

These are defined (and publicly accessible at runtime via the `BackendClient` autoload) in `scripts/http_client.gd`.

**Dev vs Prod switching**:
- By default the client uses the production backend + token (good for the hosted build).
- If you set the environment variable `GODOT_ENV=development` when running the editor (or in your OS/launch config), it will automatically switch `backend_url` to `http://127.0.0.1:8765` for convenient local testing against a dev python backend. The token value is left unchanged.

## Cheat mode (behaviors editor)

Cheat mode is gated separately on the **client** and the **backend**:

| Layer | How to enable |
|-------|----------------|
| Godot editor / local runs | `GODOT_CHEAT_MODE_ENABLED=true` (or `1` / `yes`) in your OS or editor run environment |
| Godot **web export** | Add custom feature `cheat_mode` on the Web export preset, then re-export. Vercel/Astro env vars do **not** reach the WASM client. |
| Python backend (Render) | `ANTHROPIC_API_KEY` (or set `LLM_PROVIDER` + matching key) for gameplay; `CHEAT_MODE_ENABLED=true` plus `MERCURY_API_KEY` for Save moderation |

**Web export steps** (after pulling latest `develop`):

1. Godot → **Project → Export → Web**
2. Under **Custom features**, add `cheat_mode`
3. Export the web build
4. Copy the export into your Astro project and deploy to Vercel
5. On Render, set `CHEAT_MODE_ENABLED=true` and redeploy the backend

To ship a build **without** cheat mode, omit `cheat_mode` from the export preset (or use a separate preset) and re-export.

## Debug (your own run)

The **Debug** button sits to the left of **Level Editor**. It lists the model calls of the current player's own run, with each call's reply (including its reasoning sections), prompt, model, latency and tokens. Nothing is read from server logs and there is no route that lists them.

- The server adds a `debug` list to each turn's own response (start, command, chain ticks). The client takes it out in `scripts/debug_log.gd`, keeps it in memory and in `user://debug_run.json` (the browser's storage), newest 40 calls, and clears it when a new run starts.
- It can reveal hidden realm details (prompts include the whole realm). To turn it off, set `PLAYER_DEBUG=off` on the server: no `debug` data is sent and the panel stays empty.

## Patch notes

The start screen's patch notes come from `GET /patch-notes`. The source of truth is `python/data/patch_notes.json`; edit that file for every player-visible change. The client caches the last answer in `user://patch_notes_cache.json` and shows it (or a short "not available" line) when the server cannot be reached.

## Level editor

The **Level Editor** button (to the right of Debug; below Cheat Mode when cheat mode is enabled) is **always visible** in editor and production builds.

| Feature | Behavior |
|---------|----------|
| Grid / Objects / Behaviors / Initial Message / Player Instructions | Edited in a full-screen overlay |
| Save | Upserts the level into the **browser library** (keyed by level name) and applies it to the live session |
| Load Current | Read-only snapshot of the **live session** (grid, objects, behaviors, initial message, player instructions) |
| Load Template | Bundled `res://data/level_template.json` |
| Upload / Download JSON | Import/export level files on disk or browser download |
| Import levels (.json / .zip) | Adds several level files and/or dungeon zips to the library at once. When a name already exists, a dialog asks per level: overwrite (old copy stays in version history) or skip. Imported levels are checked structurally; moderation runs when a level is loaded, saved or played, as before |
| Download dungeon (.zip) | Zips the selected library level plus every library level linked to it by exits (either direction), one `{level_name}.json` per level |

**Content validation:** Every load, save, and download runs the same behaviors structural checks and mercury-3 moderation as cheat mode (`POST /sessions/{id}/level/validate`). Requires `MERCURY_API_KEY` on the backend (separate from the gameplay LLM key).

**Play picker:** On launch, choose an **Entrypoint** level (flag in level JSON / editor checkbox). The client syncs the full local library to the server session so Exit transitions can load custom levels by name.

**Library:** Saved levels appear in the editor list; Download uses `{level_name}.json`.

## License

All code and assets in this folder are licensed under the MIT License. See the repository root `LICENSE` and `THIRD_PARTY.md`.
