# Deploying to Render (Thin Godot + Python Backend)

This setup replaces a legacy self-contained Godot game with:
- **Thin Godot client** (web export) — the only thing you expose publicly.
- **Python FastAPI backend** (`core/main.py`) — the game engine, LLM calls, sprite generation. This should **not** be directly linked or documented publicly.

Goal: Players only ever see and interact with your Godot game. The backend API is an implementation detail.

## Architecture on Render

1. **Thin Godot client hosting** (public)
   - Can be a sub-directory on your own portfolio (https://www.rodmel.me/godot/...),
     a Render Static Site, Vercel, Netlify, etc.
   - Only the built web export (index.html + .wasm + .js + .pck etc.) is exposed.
   - This is the only URL you share with players.

2. **Web Service** (semi-private, only called by the game)
   - Name e.g. `prompt-warrior-2` (whatever you chose in the dashboard)
   - Python + this `python/` directory (or the subfolder containing `pyproject.toml`).
   - For manual deploys (current setup): you configure everything in the dashboard using the commands and env var list from `render.yaml` as a reference.
   - Protected by:
     - CORS limited to the actual browser origin(s) of your portfolio page hosting the Godot client (e.g. `https://www.rodmel.me`).
     - Optional `GAME_CLIENT_TOKEN` (baked into the Godot build).
     - API docs disabled in production.

The Godot client (WASM/JS) makes `fetch` / `HTTPRequest` calls to the backend service URL. That URL will be visible in browser dev tools / network tab when someone plays — that's unavoidable for a browser game — but with the protections above, random visitors / bots / scrapers won't get useful access.

## Quick Render Setup

You are currently using **manual deployment** (not Blueprint). This is perfectly fine and is the simpler path.

### Recommended: Manual Web Service (what you're doing)
1. In Render dashboard: New → Web Service.
2. Connect the repo, set **Root Directory** to `python` (the folder with `pyproject.toml`).
3. Environment: `Python 3`
4. **Build Command** (copy exactly):
   ```
   pip install --upgrade pip uv
   uv sync --frozen --no-dev
   ```
5. **Start Command** (critical):
   ```
   uv run python -m core.main
   ```
   (Not the uvicorn CLI: `python -m core.main` drains gracefully on SIGTERM. See below.)
6. Health Check Path: `/healthz`
7. Go to the service's **Environment** tab and create these variables:

   **Secrets (never commit, set as "Secret" type when possible):**
   - `CELERIS_API_KEY` = your key (game turns with `LLM_PROVIDER=celeris`, and the content-safety check, which always uses Celeris `celeris-1`)
   - `IMG_API_KEY` = your key
   - `GAME_CLIENT_TOKEN` = a long random string (you must also bake this exact same value into `thin_godot/scripts/http_client.gd`)
   - `PLAYTEST_LOGS_TOKEN` = a different long random string, shared only with the website admin page. Leave unset to keep `GET /playtest-logs/*` disabled (404). Do not reuse `GAME_CLIENT_TOKEN`.

   **Other variables:**
   - `ENV` = `production`
   - `DISABLE_API_DOCS` = `true`
   - `ALLOWED_ORIGINS` = `https://www.rodmel.me,https://rodmel.me`   ← exact browser origin(s) of the page serving the Godot client
   - `SESSION_TTL_SECONDS` = `1800`
   - `SESSION_CLEANUP_INTERVAL` = `60`
   - `IMG_RATE_LIMIT_INTERVAL` = `0.5`
   - `IMG_MAX_RETRIES` = `3`
   - `PYTHON_VERSION` = `3.11` (or 3.12)
   - `PERSISTENT_DATA_DIR` = `/data`   (after you attach a disk and choose that mount path)

   (The `render.yaml` file in this directory is kept as a convenient reference for the commands and the list of keys above.)

After the service is live, copy its public URL (e.g. `https://prompt-warrior-2.onrender.com`) and update the `PROD_BACKEND_URL` constant in the thin Godot client, then re-export + re-upload the web build.

### Alternative (future): Blueprint via render.yaml
If you later want to switch to "Infrastructure as Code":
- Use Render → Blueprints → New Blueprint Instance pointing at this repo (or the `python/` subdir).
- The `render.yaml` contains the full spec (build/start commands, health check, suggested env var keys).
- Because you do manual deploys today, `ALLOWED_ORIGINS`, `GAME_CLIENT_TOKEN` and the two API keys are declared with `sync: false` so the dashboard values you set won't be clobbered.

**Tip:** Even when using Blueprint, the detailed guidance in the "Manual Web Service" section above is still the best place to look for the current recommended values for this project.

## Configuring the Thin Godot Client

The Godot source (outside this `python/` folder) needs to know where to call the backend.

Typical places:
- A `Config` singleton or autoload that holds `backend_url`.
- In exported HTML, you can inject via a small `config.js` that the Godot JS side reads, or use Godot's `--export` with defines, or a JSON file next to the .html that you edit at deploy time.

For the token (if you set `GAME_CLIENT_TOKEN`):
- On **every** request the client makes (POST /sessions, /start, /command, GET /state, sprite fetches, etc.), send either:
  - Header: `X-Game-Token: the-same-random-string`
  - Or query param: `?x_game_token=the-same-random-string`

This + the CORS restriction (ALLOWED_ORIGINS) makes the backend only practically usable by a properly built thin Godot client.

Main game routes now also enforce the token when `GAME_CLIENT_TOKEN` is set in production. Debug routes (/metrics, /recompute) always enforce it.

Do **not** put the backend URL or the token in plain text on your portfolio HTML page.

## What gets hidden / protected

With the settings in `render.yaml` + the code changes:
- `https://your-backend.onrender.com/docs` and `/redoc` → disabled in production.
- `/metrics` → returns 401 unless the client token is provided.
- `/recompute` → same (debug only).
- Main game routes (`/sessions`, `/start`, `/command`, sprites, `/state`, `/health`) → work for the thin client thanks to CORS + (optionally) the token.
- Direct browser visits or curl from other origins are blocked or limited.
- No public OpenAPI surface.

`/health` remains available (good for Render's health checks and your own monitoring).

## Environment Variables Reference (backend)

Required for a real game:
- `CELERIS_API_KEY` (also used by the content-safety check)
- `IMG_API_KEY`

Recommended for public deploys (set these in the Render dashboard):
- `ENV=production`
- `DISABLE_API_DOCS=true`
- `ALLOWED_ORIGINS=https://www.rodmel.me,https://rodmel.me`
- `GAME_CLIENT_TOKEN=long-random-string-here` (must also be in the thin Godot client)

Optional (have good defaults):
- `SESSION_TTL_SECONDS=1800`
- `SESSION_CLEANUP_INTERVAL=60`
- `IMG_RATE_LIMIT_INTERVAL=0.5` (protects the paid image API)
- `IMG_MAX_RETRIES=3`
- `PERSISTENT_DATA_DIR=/data` (point at the mount path of your Render instance disk)

## After Deploy

1. Deploy the backend service first (note its URL).
2. Re-export / re-deploy the thin Godot static site with the correct backend URL (and token if using one) baked in.
3. Update your portfolio page to point only at the Godot static site.
4. Test playing the game end-to-end from the public URL.
5. (Optional) Add a custom domain to the static site and update `ALLOWED_ORIGINS`.

## Troubleshooting: "No open ports detected on 0.0.0.0" + Uvicorn on 127.0.0.1:8765

This is exactly the error you're seeing. It means the process started but is listening on `127.0.0.1:8765` (localhost only inside the container) instead of `0.0.0.0` on the port Render assigned.

**Fix (use this as your Start Command on Render):**

```
uv run uvicorn core.main:app --host 0.0.0.0 --port $PORT
```

Why this happens:
- The old `uv run python -m core.main` (or a plain `python -m core.main`) was falling back to the hardcoded `127.0.0.1:8765` in `core/main.py` because either `PORT` wasn't being read at the right time, or you had an older version of the code deployed.
- Render's load balancer and port scanner only look for listeners on `0.0.0.0`.

Additional things to check in your Render service:
- Make sure you are using the **exact** command above (with `--host 0.0.0.0 --port $PORT`).
- After changing the Start Command, trigger a manual deploy (or push a commit).
- In the service settings, under "Advanced", you can also set a "Health Check Path" to `/health`.

Once the correct command is in place, you should see Uvicorn log something like:

`Uvicorn running on http://0.0.0.0:10000 (Press CTRL+C to quit)`

( the actual port will be whatever Render chose).

The recent code changes also made the `__main__` block always use `0.0.0.0` when `python -m core.main` is used, as a belt-and-suspenders measure.

## Local testing of production-like settings

```powershell
$env:ENV="production"
$env:DISABLE_API_DOCS="true"
$env:ALLOWED_ORIGINS="http://localhost:8080,http://127.0.0.1:8080"
$env:GAME_CLIENT_TOKEN="test-token-123"
uv run python -m core.main
```

Then in another terminal or browser, the protected endpoints should require the token.

## Persistent Disk (required for logs + sprite cache on Render)

Render requires a mount path other than `/` for any attached instance disk.

**Recommended mount path:** `/data`

After creating the web service (or while editing it):

1. In the Render dashboard for the service, go to **Disks** (or "Add Disk" in settings).
2. Choose a size (1 GB is often enough to start; sprite cache + logs grow over time — 5 GB+ is comfortable).
3. Set **Mount Path** to `/data`
4. Save / attach the disk. The container will restart with the disk mounted at `/data`.

5. In **Environment**, add:
   ```
   PERSISTENT_DATA_DIR = /data
   ```

The Python core will automatically put these under the persistent location:

- `/data/llm_logs/` — raw simulator prompts + responses (priceless for debugging weird game behavior). When `PLAYTEST_LOGS_TOKEN` is set, the website admin page can read playtest trajectories through `GET /playtest-logs/sessions` and `GET /playtest-logs/sessions/{session_id}/events` with `Authorization: Bearer <PLAYTEST_LOGS_TOKEN>`.
- `/data/sprites/` — the generated PNG cache (avoids re-calling the paid Imagine API on every deploy, and keeps sprites fast for players)
- `/data/obs/` — metrics snapshots + jsonl

Everything else (the actual app code, levels/, data/ agent goals, etc.) stays in the normal ephemeral checkout.

On the first request that needs a sprite after a fresh deploy with empty disk, sprites will be (re)generated on demand. Subsequent deploys will keep the cache.

You can shell into the instance (if the plan allows) and `ls /data` to inspect.

If you ever change the mount path later, update the env var to match and redeploy.

## Updating without dropping players

What makes a deploy safe for people mid-run:

- **Saved sessions.** Every request that changes a session saves it to `<PERSISTENT_DATA_DIR>/sessions/` (the disk). A new instance loads a session the first time it is asked for it. Files idle longer than `SESSION_TTL_SECONDS` are deleted.
- **Quiet client retries.** When the server cannot be reached or answers 502/503/504, the thin client resends reads, session setup and turns for about three minutes, showing "Reconnecting to the server...". Each turn carries a `request_id`, so a resent turn that already ran returns its saved result instead of being played twice. Recompute and level saves are not resent.
- **Continue after a reload.** The client keeps the session id in `user://session.cfg` (browser storage on web). On the next load the main screen shows "Continue run" if the server still has that run (hidden on 404); starting a new adventure replaces it. The in-game "Main menu" button keeps it (Continue run brings it back). "Play again" after a win or loss, starting a new adventure, or quitting the desktop build clears it and calls `POST /sessions/{id}/close`. Quiet retries apply only to in-game requests.
- **Draining.** On SIGTERM, `python -m core.main` stops starting new turns (503 with `Retry-After`, which the client retries) and lets in-flight turns and LLM calls finish for up to `SHUTDOWN_GRACE_SECONDS` (default 25). `/healthz` answers 503 while draining.
- **Versions.** Every response carries `X-Protocol-Version` and `X-Server-Build`. The client sends `X-Client-Protocol`. A client older than `MIN_CLIENT_PROTOCOL` gets 426 and reloads itself (at most once every two minutes). On a breaking change, bump `PROTOCOL_VERSION` in `core/main.py` and `CLIENT_PROTOCOL` in `http_client.gd`, keep `MIN_CLIENT_PROTOCOL` one behind until old pages are gone, and deploy the server before the client.

Render setting (Settings tab): Health Check Path `/healthz`.

Because the service has a persistent disk, Render cannot run the old and new instances side by side: it stops the old one before the new one starts, so each deploy has a short gap. Render also fixes the shutdown delay at 30 seconds for services with a disk, so the app drains for at most 25. The retries, saved sessions and request ids are what carry players across the gap. A turn still running after 25 seconds of draining is cut off; the client resends it to the new instance, which plays it from the last saved state.

## Notes / Gotchas

- Sprite generation and LLM calls cost money. The rate limiting and retries we added help, but set reasonable `IMG_RATE_LIMIT_INTERVAL`.
- The `PERSISTENT_DATA_DIR` (and thus llm_logs/, sprites cache, obs/) now live on the Render instance disk you configured. They are useful for debugging but you can periodically clear subdirectories via the shell or add a small cleanup task if desired.
- Sessions live in memory and are saved to `<PERSISTENT_DATA_DIR>/sessions/<id>.json` after every change, so a restart resumes them (see below). Render free tier will spin down after inactivity — first player after a while may see a cold start delay.
- For the legacy Godot game you had before, this is a full architecture change (now client/server). Make sure your thin Godot client matches the current `RenderState` contract.

If you run into build issues with `uv` on Render, a common fallback build command is:

```
pip install -U pip
pip install -r requirements.txt
```

Generate the requirements file (when needed) with:

```
uv export --format requirements-txt --no-dev --output-file requirements.txt
```

Then commit the (large) requirements.txt or add it only for the deploy.

Good luck with the launch!
