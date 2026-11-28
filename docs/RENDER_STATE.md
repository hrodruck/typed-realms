# RenderState Contract (v0.9 — Phase 3 Thin Godot Initial Cut)

This document defines the JSON contract between the **Python Core** (`prompt-warrior-core`) and the **Thin Godot Frontend**.

**Phase 3 status**: This is the contract for the thin Godot client. The client must visually and behaviorally match the original Godot client layout. The sprite/image pipeline (real Grok Imagine assets + full thin client consumption) is now complete and stable (v1.1). Early phases used placeholders; current state uses real generated sprites with dynamic updates.

## Goals

- Keep the Godot frontend as dumb as possible (pure I/O + rendering only).
- Python owns **all** game logic, state, prompts, LLM calls, and (in future) sprite/image generation.
- The contract must be stable enough for independent evolution of both sides.
- **Strict information hiding for the thin client**: The normal thin Godot player client must **never** see raw LLM prompts, raw responses, internal thinking, engine internals, or any of the special meta commands available in headless human mode (`snapshot`, `load`, `status`, `recompute` as a meta command, `last`, etc.). These are intentionally withheld. Debug / agent views can be added later via explicit opt-in mechanisms.

---

## Core Endpoints (Phase 3 Initial Cut)

| Method | Path                                      | Purpose                                      |
|--------|-------------------------------------------|----------------------------------------------|
| GET    | `/health`                                 | Health check                                 |
| POST   | `/sessions`                               | Create a new game session                    |
| POST   | `/sessions/{id}/start`                    | Start a new run                              |
| POST   | `/sessions/{id}/command`                  | Send player command (normal game input only) |
| POST   | `/sessions/{id}/recompute`                | Re-run the last command from backup          |
| GET    | `/sessions/{id}/state`                    | Get current renderable state                 |
| GET    | `/sessions/{id}/debug/llm-turns`          | Per-turn inner simulator response bodies (debug UI) |
| GET    | `/sessions/{id}/placeholder_image` (or similar) | Placeholder image endpoint (see below)   |

**Important (Thin Client Constraints)**:
- Normal gameplay uses only `RenderState` from `start`, `command`, `recompute`, and `state`.
- The optional debug endpoint returns inner text between `<response>` tags (tags omitted) per turn — not part of `RenderState`.
- Headless meta commands (`snapshot`, `load`, `status`, etc.) remain unavailable to the thin client.

---

## RenderState (response payload) — Phase 3 Initial Cut

This is the main object the frontend receives after `start`, `command`, or `state`.

```json
{
  "session_id": "uuid-string",
  "turn_number": 12,

  "grid": [
    ["Wall", "Wall", "Wall", ...],
    ["Wall", "Floor", "Floor;PlayerBody", ...],
    ...
  ],   // Variable size array (not assumed 10x10). Multiple objects separated by ";"

  "objects": {
    "PlayerBody": {
      "z_index": 500,
      "in_grid": true,
      "state": "Healthy warrior (18 health)",
      "sprite_description": "armored adventurer with flowing red cape"
    },
    "MysticFountain": { ... },
    "BloodSlime_3": { ... }
    // ... all relevant objects
  },

  "narrative": "You swing your sword at the blood slime...",

  "player_instructions": "You have 2 actions per turn. Both can be either 1 movement or 1 interaction...",

  "inventory": ["pebble", "tinderbox"],

  "sprite_urls": {
    // Populated with real /sessions/{id}/sprites/{name}/64 (and sprite_high_urls for 256px) once the image pipeline is active.
    // Empty only for objects that have no sprite_description.
  },

  "has_ended": false,
  "has_won": false,
  "has_lost": false,
  "new_level": "",

  "thinking": false,
  "error": null
}
```

**Historical Phase 3 Placeholder Rules** (early thin client cut only):
- Early development used solid white/gray squares or 204 responses while the real sprite pipeline was being built.
- Current implementation (v1.1) uses real Grok Imagine sprites with the rules above. The placeholder era is over.

### Important Notes

- `grid` always uses **object names** (v2 format only). No more 4-digit codes.
- `objects` is the source of truth for `sprite_description` and `state`.
- The frontend should use `sprite_description` changes (in future phases) to decide when to invalidate/regenerate sprites.
- `narrative` is already formatted for display (with typewriter effect handled on the Godot side).
- `player_instructions` is per-level UI hint text (from level JSON `PlayerInstructions`). The thin client shows it in the lower-right panel when not hovering a grid cell.
- The thin client must treat the RenderState as the **sole source of truth** for what the player sees. No duplication of internal fields.

---

## Sprite Endpoints (Real Grok Imagine Pipeline)

When the Python core has a valid `IMG_API_KEY`, the following endpoints serve actual generated PNGs:

| Method | Path                                              | Purpose                                      |
|--------|---------------------------------------------------|----------------------------------------------|
| GET    | `/sessions/{id}/sprites/{object_name}/64`         | Low-res sprite for grid rendering (64×64)    |
| GET    | `/sessions/{id}/sprites/{object_name}/256`        | High-res sprite for hover/preview (256×256)  |

**Important contract rules**:
- The server always uses the *current* `sprite_description` from the live session state for that object (the URLs in `RenderState` are just convenient hints).
- Objects with empty `sprite_description` return 404.
- The PNGs have the magenta background removed (transparent where appropriate) so they composite cleanly.
- Clients should respect `z_index` from the `objects` dict when layering multiple sprites in one cell.

## Future Extensions (Post Initial Sprite Cut)

- Optional debug fields (raw prompt/response, persisted_keys, logs) behind an explicit opt-in or separate dev endpoint — **never** shown to normal thin client players.
- `thinking` progress updates (currently just a boolean; streaming thoughts are future).
- Authentication / multi-session ownership when needed.

---

**Status**: v1.1 (June 2026) — Sprite / image pipeline complete.

- Backend: Full Grok Imagine ownership, description-hashed cache, chroma-keyed transparent PNGs, dual-size (64/256) serving, `sprite_urls` + `sprite_high_urls` hints in RenderState.
- Thin client: 64px z-ordered grid compositing, 256px hover, proactive/synthesized fetches for late-described objects, strict `sprite_description`-only logic (no meta spam), cache invalidation on visual change, and correct rendering + hover text for dynamic state (e.g. death → corpse).
- All previously reported client consumption bugs (blue squares on corpses, stale sprites, missing hover descriptions, Inventory 404 floods) resolved.
- Debug probes removed; pipeline is quiet and robust. Image phase ended.
