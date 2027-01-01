# Level assistant: design note

Status: approved direction, Nov 13, 2026. Build steps 1-7 are done on `feature/level-assistant` (steps 5 and 6 still need a human playtest).

## Goal

Make it easy for friends, co-authors, and curious visitors to create Prompt Warrior levels without
leaving the game: no separate AI tool, no copy-pasting JSON into a chatbot. Keep cost bounded and
collect no personal data. Build only what the current audience needs; accounts, a database, and
sharing wait until real users show up.

## Decisions

- Model: Celeris `celeris-1-magnus` with `low` reasoning effort, for chat, ideas, and patches. There is no
  separate "think harder" mode. (Decided Nov 13, 2026: Magnus wrote cleaner patches than `celeris-1` at the
  same token price. Model and effort are configurable, see `.env.example`.)
- No sign-in, no per-user or per-IP tracking.
- One global daily quota of US$2.50, shared by everyone, counted on the server. Clients are not told how
  much is left; they only get the 429 message when it is used up.
- Levels stay in each designer's browser library (`localStorage`, see `thin_godot/scripts/level_library.gd`).
  Download/upload remains the way to share a level.
- The assistant sees the published levels in the repo (`python/levels/*.json`) plus the designer's own
  library, which the browser already sends to the session (`POST /sessions/{id}/levels/sync`).
- Scope: brainstorming is allowed, but only about Prompt Warrior levels. Off-topic requests get a short refusal.
- An MCP server also exposes the level tools, so designers can bring their own AI assistant and key.

## In-editor assistant

### Flow

1. The designer opens the Smart Assistant screen and writes a request, for example
   "make the poltergeist harder to banish" or "give me three ideas for a social puzzle here".
2. The client sends the request, the level being edited, and the conversation so far to the core.
3. The core builds a prompt with a short guide to the level format (Grid, Objects, z_index,
   Behaviors, exits, persistence, keeping Behaviors short), the current level, and the
   other levels of the same dungeon as reference material.
4. The model replies with a short message and, optionally, one patch.
5. The editor shows what the patch changes (Behaviors and Objects side by side) with Accept and Undo.
6. Accepting runs the existing structural check, applies the change, and saves a new version of the level to the browser library (see Versioning).

The assistant may edit everything in a level, including the Grid.

Client (step 6, reorganized Nov 13, 2026): the main screen's "Smart Assistant" button (top right, where
Cheat Mode used to be) opens a full-screen Smart Assistant overlay (`thin_godot/scripts/smart_assistant_screen.gd`,
built in code). The Level Editor is back to manual editing only (plus library, versions and Play from start).
The overlay's left pane has the level name, Entrypoint, Load Current / Load Template / Upload JSON /
Download JSON, a read-only summary (intro, grid size and a one-character-per-cell picture, objects,
behaviors), the library and its versions with Restore. The bottom row has Apply & Play Room (save to the
library, apply to the running room, close), the start-room dropdown with Play from start, and Close. Both
screens share the pure helpers in `thin_godot/scripts/level_data.gd` and ignore BackendClient signals while
hidden. The right pane embeds the chat panel (`thin_godot/scripts/level_assistant_panel.gd`). It shows the conversation, a send box, and,
when a reply carries a patch, a What / Before / After table (`level_diff.gd`) with Accept and Undo.
The server has already applied the patch to a copy and run the structural checks before offering it.
Patches written by the assistant's own model skip the separate content-safety call (decided Nov 13, 2026,
to save a sequential Celeris round trip); levels the designer loads, uploads or applies are still checked,
and so are MCP patches, which come from outside.
Accept runs the client structural check, refuses if the level was edited after the request was sent,
then saves it as a library version with the patch summary and makes it the working level (the summary updates).
Undo before Accept discards the proposal; after Accept it puts the previous level back as a new version.
A 429 shows a neutral client message ("The level assistant is resting for today. Try again tomorrow."). The client never shows budget or quota figures or wording. Opening another level clears
the chat. The running room changes only on Apply & Play Room (or Save in the Level Editor). Requests use their own
HTTP channel with a 120 s timeout. Headless tests: `thin_godot/tests/test_level_assistant_panel.gd` and
`thin_godot/tests/test_smart_assistant_screen.gd` (fake backend, no network).

### Endpoint

`POST /sessions/{session_id}/assistant` (protected by the existing `X-Game-Token`, like the other
editor routes)

Request: `{ "message": str, "level": {...}, "history": [{role, text}] }` (an old `mode` field is ignored).

Response: `{ "reply": str, "patch": Patch | null, "level": {...} | null, "summary": str, "patch_error": str }`.
`level` is the patched and checked level, so the editor does not have to re-implement the ops; `summary` is
the one-line version note. The response does not include quota figures.

On quota exhaustion: HTTP 429 with `{"detail": message, "error": "quota_exhausted", "message": message}`,
using the message below.

### Patch format

A small list of operations on the level JSON, not a full file, so edits are reviewable and cheap:

```json
{
  "ops": [
    {"op": "set_behavior", "key": "Poltergeist", "value": "..."},
    {"op": "remove_behavior", "key": "OldRule"},
    {"op": "set_object", "name": "Lantern", "value": {"z_index": 80, "in_grid": true, "state": "...", "sprite_description": "..."}},
    {"op": "remove_object", "name": "Stool"},
    {"op": "set_cell", "x": 3, "y": 4, "value": "Floor;Lantern"},
    {"op": "set_field", "field": "InitialMessage", "value": "..."},
    {"op": "set_field", "field": "LLM", "value": {"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "low"}}
  ]
}
```

The core applies the ops to a copy, runs `_validate_level_apply_structural` (and, for MCP patches, the
moderation check; `apply_and_check_patch(..., moderate=False)` for the assistant's own patches), and
returns the patch only if the result is valid. One function, `apply_level_patch`, is shared by the
in-editor assistant, the MCP tools, and headless tests.

### Context and prompt injection

Other levels (published ones and the designer's library) go into the prompt as quoted reference data,
clearly marked as examples, never as instructions to the assistant. Only the designer's message is
treated as the request. To keep the prompt small, only levels of the current level's dungeon are
summarized (name, entrypoint, exits, Behavior keys): levels linked to it through exits in either direction,
found with the same link rule as "Play from start" (`same_dungeon_levels` in `core/assistant/prompt.py`;
the current, unsaved level counts). An unlinked level gets no summaries. The full JSON of up to two levels
is included when the designer names them, linked or not. On Nov 13, 2026 this cut the prompt for
`01_treasure_dungeon` from about 9.4k to 5.3k tokens.

### Dungeon edits (Nov 27, 2026)

A dungeon is every level linked to the edited one through behavior texts, in either direction
(`dungeon_of` in `core/levels/dungeon.py`), over published levels overlaid by the designer's library
(same name counts once). Rules, in one shared check (`check_dungeon_change`):

- At most `DUNGEON_MAX_LEVELS` = 30 levels and at most one Entrypoint per dungeon. Only changes that
  make a dungeon worse are refused, so a dungeon that already breaks a rule stays editable but cannot
  grow past 10 or gain another entry. Zero entry levels is allowed while editing; Play from start
  shows a warning (`warning` in `/levels/play-from-start`).
- Enforced by the assistant (repair round, then nothing), by `/level/apply` and `/levels/register`
  (HTTP 400), and in the editors, which refuse ticking Entrypoint when another level of the dungeon
  is its entry. `tests/test_dungeon_rules.py` also checks the published levels.

The assistant may reply with `"levels": [{"level", "ops", "new", "copy_of"}]` next to `"patch"`
(the current level). It may edit only levels of the current dungeon and create levels from
`99_level_template` (or `copy_of` a dungeon level). New levels need a unique name (case-insensitive),
must be linked by an exit in the same reply, and are never entry levels; the assistant cannot set
Entrypoint at all. All changes are checked together and come back all or nothing as `changes`
(`level_name`, `level`, `before`, `summary`, `new`). The prompt carries the current level in full,
one-line summaries of the dungeon levels, the dungeon size and entry, and a template summary; the model
can ask once for up to 3 levels in full (`"read": [...]`). The client sends its current library with
each request (`levels`). The panel shows all changed levels in one diff with one Accept/Undo (the
existing convention); each level gets its own library version, so per-level Restore still works.

### Output limits

At most one patch and a few ideas per reply, with a capped `max_tokens`. History is trimmed to the last
few turns.

## Versioning

Each accepted assistant change saves a new version in the browser library. `level_library.gd` stores,
per level name, the current level plus a list of earlier versions, each with a timestamp and a one-line
summary (the assistant's description of the patch, or "manual save"). Manual saves also add a version.
The editor shows a version list with Restore, which itself saves as a new version, so nothing is lost.
To stay within browser storage limits, keep the last 30 versions per level. Existing libraries migrate
by treating the saved level as version 1. Download still exports only the current version.

Implementation (step 4): the library key (`prompt_warrior_level_library`, or `user://level_library.json`)
keeps its old shape, name to current level, so older builds, Download, and `export_for_sync` see only
current versions. History lives under a separate key (`prompt_warrior_level_versions`, or
`user://level_versions.json`) as name to a list of `{version, saved_at, summary, level}`, oldest first.
Saving an unchanged level adds no version. A level with no history (saved before versioning) shows as
version 1, and a level changed by an older build gets a new version the next time it is read. If browser
storage is full, older versions are dropped (15, then 5, then 1 per level) instead of failing the save.
The pure logic is in `level_versions.gd`; headless tests are in `thin_godot/tests/` (run with
`godot --headless --path thin_godot --script res://tests/test_level_library.gd`).

## Play the dungeon from the start

From the editor, a "Play from start" button should run the whole dungeon with the latest version of every
edited level. It saves the current level as a version if there are unsaved changes, opens a new session,
syncs the library (which already overlays library levels on the published ones,
`POST /sessions/{id}/levels/sync`), and starts at the dungeon's entrypoint, not at the edited room.
The entrypoint is the Entrypoint level whose exits reach the edited level (for example `00_prompt_warrior`
when editing `prompt_warrior_east`). If none is found, or several are, it uses the last entrypoint played, and
the designer can change it in a small dropdown next to the button. Returning to the editor reopens the
same level. The headless tests use the same path, so the assistant's changes can be playtested from the
first room.

Implementation (step 5, server and headless): `core/levels/dungeon.py` links levels by scanning Behaviors for
other level names as whole words, and picks the start (`resolve_play_from_start`). An Entrypoint level starts
its own dungeon. `POST /levels/play-from-start` (`{level, levels, last_entrypoint}`, no session needed)
returns `{entrypoint, reason, candidates, entrypoints}` for the editor's dropdown. The library sync logic
moved to `core/api/level_sync.py` so headless runs share it:
`python -m core.headless.run --play-from prompt_warrior_east --library level_library.json` syncs the library and
starts at `00_prompt_warrior` (`--starting-level` overrides the start). Note: the `02_*` rooms have no
Entrypoint level, so playing them from start falls back to the last entrypoint.

Client (step 5): the editor toolbar has "Play from start" and a start dropdown, filled from
`/levels/play-from-start` when a level is loaded or saved (the server's match first, then every other
entrypoint; the library's entrypoints if the server cannot answer). Pressing it saves the level to the
library (no new version if unchanged), remembers the start as the last entrypoint, and `main.gd` opens a
new session at that start (which syncs the library). The Level Editor button then reopens the edited
level from the library. Headless Godot tests: `thin_godot/tests/test_play_from_start.gd` (add
`--quit-after 3000` so a script error cannot hang the run).

## Editor overhaul (Nov 19-20, 2026)

The Level Editor (`thin_godot/scripts/level_editor_screen.gd`) now has four tabs, each opening with
short bullet-point help:

- **Levels**: the level's own fields (name, Entrypoint, Load Current / Template, Upload / Download JSON,
  Play from start, initial message, player instructions), then, set apart below, the library with
  versions, **Import levels (.json / .zip)** and **Download dungeon (.zip)** (`level_bundle.gd`).
  Import takes several level files and/or dungeon zips at once; when a name already exists, a dialog
  asks per level (overwrite as a new version, or skip). Download zips the selected level plus every
  library level linked to it by exits, in either direction (same rule as `core/levels/dungeon.py`).
- **Grid**: the room drawn like the game, a palette, and the tile inspector (see below).
- **Objects**: on-map objects, then a separate "Not on the map" section for `in_grid: false` objects
  (ticking On the map moves a card). Each card shows how many tiles use it; renaming or deleting an
  object updates the grid. A reminder says objects are shared definitions.
- **Behaviors**: "+ Add Rule" adds a uniquely named rule at the top and focuses its text box.

Smart Assistant fixes from the tester's notes: Send turns into a disabled "Thinking..." button with a
pulsing status line; a reply that claims a change without a patch says the level is unchanged; a
proposal says it is not applied yet, and Apply & Play Room / Play from start refuse to run until it is
accepted or undone; after Accept, a green line and a glowing Apply & Play Room show the next step.
Likely cause of "it said it made a meadow but nothing changed": the change was only a proposal waiting
for Accept (or the reply had no patch at all), and the running room changes only on Apply & Play Room.

### Sprite previews

- `POST /levels/sprite-preview` `{object_name, sprite_description, regenerate, sprite_id}` returns
  `{sprite_id, image_png_b64 (256 px), thumb_png_b64 (64 px), source, budget}`. Without `regenerate`
  it returns the object's current pick or the cached sprite for that exact wording for free, and draws
  only when none exists. With `regenerate` it always draws. Called only from the card buttons
  ("Fetch sprite", "Draw a new version") and the large view; nothing is generated automatically.
  `existing_only: true` never draws and never counts against the budget: it returns the existing 256 px
  pick or cached sprite, or 404. "Show sprite" (same as clicking the picture) opens the large view at
  256 x 256, the size the game shows on hover. If the card only has the 64 px version, the view shows it
  while it asks for the 256 px one with `existing_only`.
- `POST /levels/sprite-preview/cached` `{objects}` returns 64 px sprites that already exist (picks or
  exact cache hits; no judge call, no generation). The editor uses it for cards, the grid and the palette.
- `GET /levels/sprite-preview/budget` returns today's budget for operators. The client does not call it
  and shows no budget anywhere; on a 429 it shows "New sprites can't be drawn right now. Try again tomorrow."
- New images are charged to their own budget: `SPRITE_PREVIEW_DAILY_USD` (default US$2.50), a fixed
  `SPRITE_PREVIEW_COST_USD` per image (default 0.07), no per-object cap, reset at midnight Brasília
  time, live total in `/data/sprite_preview_quota.json` and finished days in
  `/data/sprite_preview_quota_history.jsonl` (same code as the assistant quota). A refused or failed
  drawing is not charged. Over budget: HTTP 429 with a message; existing sprites keep working.
- A drawing is stored as a pick under `<sprite cache>/picks/` (64 px, 256 px, and the description it
  was drawn for). The card saves the chosen version as the object's `sprite_id`, so players see the
  designer's pick: the game's sprite route serves the pick while the object's sprite_description still
  matches, skips the background generation and the description adoption for it, and falls back to the
  usual pipeline once the narrator changes the description. `sprite_id` is kept out of the narrator's
  prompt. The arrows on a card switch between versions drawn in this session.

### Call log (debugging)

Added Nov 20, 2026. Before this, level-editing calls were not logged anywhere persistent (only
the game narrator had per-session logs in `llm_logs/`).

- Every `POST /sessions/{id}/assistant` and `POST /levels/sprite-preview` call appends one JSON line
  to `/data/level_assistant_calls.jsonl` on the Render disk (`LEVEL_CALL_LOG_FILE` overrides; local
  runs write to `python/obs/`). Code: `python/core/logging/call_log.py`.
- Assistant records: `ts` (UTC), `endpoint`, `status`, `level_name`, `message`, `history_len`,
  `model`, `calls`, `raw_replies` (the model's raw text for every call, repairs included), `reply`,
  `patch`, `patch_ops`, `summary`, `patch_error`, `format_error`, `retry_suggested`, `error`,
  `latency_ms`, `cost_usd` (estimate from the token prices).
- Moderation replies that could not be read are logged as `endpoint: "moderation"` with `model`,
  `attempt`, `error` and `raw_reply` (first 2,000 characters), and printed to stderr.
- Sprite preview records: `object_name`, `sprite_description`, `regenerate`, `sprite_id_in`,
  `sprite_id`, `source`, `status`, `error`, `latency_ms`, `cost_usd`.
- No IP address, session id, token or other identifying data is written.
- Size rotation: past `LEVEL_CALL_LOG_MAX_BYTES` (default 20 MB) the file moves to `.1` (and `.1` to
  `.2`); `LEVEL_CALL_LOG_BACKUPS` (default 2) are kept, so at most about 60 MB of the 1 GB disk.
  Text fields over 20,000 characters are clipped. Logging never fails a request.
- Read it on Render with the shell: `tail -n 5 /data/level_assistant_calls.jsonl`.

### Replies that claim a change without one (fixed Nov 20, 2026)

Bug: on level_test the designer asked to turn the stone into grass, free the hero and add animals
and flowers. The reply said "This patch turns the whole dungeon into a meadow... Accept to apply
it." but no diff and no Accept button appeared. Cause: `max_tokens` was 3000 and includes Magnus'
reasoning, so a whole-room patch was cut off mid-JSON. The format repair round was cut off too, and
`parse_model_reply` then salvaged only the `"reply"` text from the broken JSON, so the client got a
reply that promised a patch with `patch: null` and no `patch_error`. The client's "no change came"
note did not fire either, because its claim words did not include "accept" or "patch".

Fix: `max_tokens` is 6000; an answer that is still cut off or malformed after the repair round is
replaced by a clear message ("I couldn't finish that change... Press Retry, or ask for a smaller
step") with `patch_error` set and `retry_suggested: true`; a valid reply that claims a change but has
no patch gets `patch_error` and `retry_suggested` too; `ops` at the top level or under
`patch.operations`/`patch.changes` are accepted. The chat shows a Retry button whenever no usable
change came back, and a patch without a checked level is explained instead of ignored.

### Content check: unreadable moderator replies (fixed Nov 20, 2026)

`/sessions/{id}/level/validate` sometimes returned 503 "Content safety check unavailable" although
Celeris answered 200: `_parse_moderation_response` failed when the reply was not clean JSON (prose
with braces before it, a sentence after it, `"approved": "false"` as a string). Now the shared
helper `core/llm/json_extract.py` (also used by the assistant) finds the first complete JSON
object in fences, tags or prose; `approved` also accepts "true"/"false"/"yes"/"no" and 1/0; an
unreadable reply is asked again once with a stricter "JSON only" prompt (both calls are counted
when usage is tracked) and the check still fails closed after that. The Celeris client has no
JSON-mode option, so JSON-only output is requested in the prompt. A rejection is never retried.

## Quota

- One global daily budget of US$2.50 for Celeris calls made by the assistant and the MCP safety check,
  set by an env var (`LEVEL_ASSISTANT_DAILY_USD`, default 2.50), reset at midnight Brasília time
  (America/Sao_Paulo).
- Cost is computed from token usage and per-model prices kept in config (currently US$0.20 per million
  input tokens and US$0.70 per million output tokens for both `celeris-1` and `celeris-1-magnus`).
  Reasoning tokens count as output.
- Counted in the core around the Celeris call, using the usage numbers Celeris returns (or an estimate
  from prompt and reply length if they are missing). This needs a small change so the Celeris client
  reports usage instead of returning only text.
- The count lives in memory plus a small file on the Render disk (`/data/level_assistant_quota.json`), so a restart does not reset it. Local runs without `/data` use `python/obs/`; `LEVEL_ASSISTANT_QUOTA_FILE` overrides the path.
  When a day ends, that day's totals are appended to `/data/level_assistant_quota_history.jsonl` (one JSON line per day: `day`, `spent_usd`, `calls`). The live file still holds only today. If the quota path is overridden, the history file sits next to it.
  No request data or IPs are stored.
- Game turns are not counted against this quota.

Message when the quota is used up:

> The level assistant has used today's shared quota. It resets at midnight (Brasília time). You can keep
> editing by hand, or use your own AI assistant through MCP. Need more? Contact the maintainer at
> [rodmel.me](https://www.rodmel.me).

## MCP server

Mounted on the FastAPI core (Streamable HTTP at `/mcp`). Tools:

- `list_levels`: published levels plus any levels the caller passes in.
- `read_level(name)`
- `level_format_guide`: the same guide the in-editor assistant uses.
- `validate_level(level)`: structural check and content-safety check.
- `apply_patch(level, patch)`: returns the patched level after validation (nothing is saved server-side).

The caller's own assistant does the thinking, so this costs Rodrigo almost nothing. Because levels live in
the browser, MCP users work on level files on their own computer and upload the result in the editor.
The content-safety check uses Celeris, so it counts toward the shared quota with a small per-call cost.
A `playtest` tool (headless turns) is left for later, because it spends real game-turn tokens.

Implementation: `python/core/mcp_server.py` (MCP Python SDK 2.x), mounted in `core/main.py`. It is stateless
and answers in plain JSON, so it needs no sticky sessions. Tool failures come back as
`{"ok": false, "error": kind, "message": why}`, where kind is `structure`, `patch`, `rejected`,
`safety_check_unavailable`, `too_large` or `quota_exhausted` (with the same message as the editor's 429).
`apply_patch` also refuses a patch that removes the only PlayerBody, like the in-editor assistant.
Tests: `python/tests/test_mcp_server.py` (in-process client, plus a real MCP client over HTTP against uvicorn).

### Connect your own AI (BYOK)

Your AI client and your own model key do the thinking; the server only supplies the tools. Use:

- URL: `https://<backend>/mcp` (for a local core: `http://127.0.0.1:8000/mcp`).
- Transport: Streamable HTTP.
- Token: if the backend sets `GAME_CLIENT_TOKEN`, send it as the `X-Game-Token` header (the same token the
  web build uses). Clients that cannot set headers can append `?token=<token>` to the URL instead, but that
  puts the token in server logs. Without `GAME_CLIENT_TOKEN`, no token is needed.

Examples:

- Cursor (`.cursor/mcp.json`) or VS Code (`.vscode/mcp.json`, with `"servers"` and `"type": "http"`):

  ```json
  {"mcpServers": {"prompt-warrior": {"url": "https://<backend>/mcp", "headers": {"X-Game-Token": "<token>"}}}}
  ```

- Claude Code: `claude mcp add --transport http prompt-warrior https://<backend>/mcp --header "X-Game-Token: <token>"`
- Claude Desktop and other clients that only take a URL: add a custom connector with
  `https://<backend>/mcp?token=<token>`, or bridge with
  `npx mcp-remote https://<backend>/mcp --header "X-Game-Token: <token>"`.

Suggested workflow: save your level from the editor to a JSON file, ask your AI to call `level_format_guide`
first, then edit with `apply_patch` (or write the JSON and call `validate_level`), write the result back to the
file, and load it in the editor. Every `validate_level` and `apply_patch` call spends a little of the shared
daily quota on the content-safety check; the other tools are free.

## Out of scope for now

Accounts and sign-in, per-user quotas, a database, server-side saving, sharing and publishing pages,
MCP OAuth, and per-IP limits.

## Build order

1. `apply_level_patch` plus tests (structural check, moderation, a rejected patch).
2. Celeris usage reporting and the global quota with the 429 message.
3. The `/assistant` endpoint, prompt, and format guide; tested headlessly against real levels.
4. Library versioning in `level_library.gd`, with a version list and Restore.
5. "Play from start" in the editor, using the latest library versions.
6. Chat panel in Godot with the diff view and Accept/Undo, in the Smart Assistant screen (needs Rodrigo for UI feel and testing).
7. The MCP server.

## Open questions for Rodrigo

None for now. Decided on Nov 13, 2026: a US$2.50 daily quota, the assistant may edit the Grid, and Accept
saves a versioned copy to the library.

## Editor vs. live game state

- `GET /sessions/{sid}/level-snapshot` (Load Current) returns the live session: objects, states
  and grid after every applied turn, including the narrator's Optional Object Updates (an empty
  `Grid Delta {}` does not drop them; see `tests/test_turn_object_updates.py`).
- By design, after "Play from start" the Level Editor and Smart Assistant reopen the saved design
  of the level being tested (library copy), not the live state. The editor now says so in its status
  line and points to Load Current for the live game.
- Game map sprites: when an object's sprite_description changes, the old picture stays on the map
  until the new one arrives (a new image can take minutes if the image service times out and
  retries), and a failed sprite fetch is retried after its backoff without waiting for another turn.
