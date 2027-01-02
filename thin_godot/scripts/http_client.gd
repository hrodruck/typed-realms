extends Node

## Thin HTTP client for the Phase 3 Python Prompt Warrior Core backend.
##
## Registered as an Autoload singleton named "BackendClient".
## Do not give it a class_name that matches the autoload name.
##
## Responsibilities:
## - Only public game endpoints (no meta commands, no raw LLM exposure).
## - Session lifecycle management (the client owns the session_id).
## - Emits clean RenderState dicts matching the contract in RENDER_STATE.md v0.9+.

signal state_received(state: Dictionary)
signal world_shared(world_id: String)
## Mid-game language change: translated instructions, Sprite View, and latest narration.
signal language_updated(state: Dictionary)
signal error_occurred(message: String)
signal thinking_changed(is_thinking: bool)
signal behaviors_received(data: Dictionary)
signal behaviors_updated(data: Dictionary)
signal behaviors_rejected(detail: String)
signal level_snapshot_received(data: Dictionary)
signal level_validate_approved()
signal level_validate_rejected(detail: String)
signal level_applied()
signal level_apply_rejected(detail: String)
## GET /patch-notes answered ({client_version, entries}); never emitted on a failure.
signal patch_notes_received(data: Dictionary)
signal catalog_received(levels: Array)
## Result of POST /levels/play-from-start ({level, entrypoint, reason, candidates, entrypoints});
## an empty "entrypoints" list with "ok" false when the server could not answer.
signal play_from_start_resolved(result: Dictionary)
## Level assistant (POST /sessions/{id}/assistant): a reply dict {reply, patch, level, summary, patch_error},
## or a failure message. On HTTP 429 the message is ASSISTANT_LIMIT_MESSAGE (no quota figures or wording).
signal assistant_replied(data: Dictionary)
signal assistant_failed(message: String, quota_exhausted: bool)

## Level editor sprite previews (POST /levels/sprite-preview): data is
## {sprite_id, image_png_b64 (256 px), thumb_png_b64 (64 px), source, budget}.
signal sprite_preview_received(object_name: String, data: Dictionary)
signal sprite_preview_failed(object_name: String, message: String, budget_exhausted: bool)
## Existing sprites only (POST /levels/sprite-preview/cached): name -> {thumb_png_b64, source}.
signal cached_sprites_received(sprites: Dictionary)
## The server is unreachable (e.g. restarting for an update); requests are being retried quietly.
signal reconnecting(active: bool)
## A saved run (from before a reload) was found on the server; its state follows via state_received.
signal session_resumed()
## The narration of the turn in flight, as the server writes it (whole text so far each time).
## The turn's state_received still follows with the final narration.
signal narration_streamed(text: String)
## Answer to check_saved_session(): whether a saved run can be continued (main screen button).
signal saved_session_checked(available: bool)
## Playing together: a polled /state (multiplayer), the run disappearing, a saved display name.
signal poll_received(state: Dictionary)
## Server push: a tick started playing (the next state follows on poll_received).
signal world_moving()
## Server push: the Player View of a tick another player triggered, as the model writes it.
signal narration_pushed(text: String)
signal session_gone(message: String)
## Non-blocking notice, such as a bad ?resume= code that was cleared after /start failed.
signal notice_occurred(message: String)
## The server build header changed (a deploy). Open tabs must accept the next world_version.
signal server_build_changed(build: String)
signal member_name_saved(name: String)
## The server's copy of this seat's nine hotkey slots, after save_hotkeys.
signal hotkeys_saved(slots: Array)

const LevelData := preload("res://scripts/level_data.gd")
const DebugLog := preload("res://scripts/debug_log.gd")
const PatchNotes := preload("res://scripts/patch_notes.gd")
const PlaytestTags := preload("res://scripts/playtest_tags.gd")
const LockLevel := preload("res://scripts/lock_level.gd")
const PlayerPrefs := preload("res://scripts/player_prefs.gd")
const MP := preload("res://scripts/multiplayer_sync.gd")
const ASSISTANT_TIMEOUT_SEC := 120.0
## No request may wait forever: a game turn (narrator) gets 5 minutes, editor tools a minute.
const GAME_TIMEOUT_SEC := 300.0
const TOOLS_TIMEOUT_SEC := 60.0
const SPRITE_PREVIEW_TIMEOUT_SEC := 120.0

## Client/server contract version (server: core.main.PROTOCOL_VERSION). A server that no longer
## supports this client answers 426 and the page reloads to get the new build.
const CLIENT_PROTOCOL := 2
const PROTOCOL_HEADER := "X-Client-Protocol: 2"  # keep the number equal to CLIENT_PROTOCOL
## Survives a page reload (IndexedDB on web), so a reload resumes the run.
const SESSION_FILE := "user://session.cfg"
const DEV_SESSION_FILE := "user://session_dev.cfg"  # dev and prod share the origin's storage
## In-game requests that are safe to resend: setup steps, state reads, and turns (sent with a
## request_id, so the server answers a resent turn from its saved result instead of playing it
## twice). Main screen requests (catalog, saved-run check, Continue) are never resent.
const RETRYABLE_TYPES := ["create", "levels_sync", "start", "command", "state", "language"]
## About three minutes in total: enough for a server restart during a deploy.
const RETRY_MAX_ATTEMPTS := 20
const RETRY_MAX_DELAY_SEC := 10.0
const RELOAD_GUARD_SEC := 120

# -----------------------------------------------------------------------------
# Production deployment values (for static hosting at https://www.rodmel.me/godot/index.html )
# These are intentionally public and accessible inside the game via the
# BackendClient autoload singleton, e.g.:
#   BackendClient.backend_url
#   BackendClient.game_client_token
# The token is sent on *every* request as the "X-Game-Token" header.
#
# Defaults to production. If GODOT_ENV environment variable is exactly "development"
# (set in your OS / editor run settings / launch.json etc.), we switch backend_url
# to localhost for convenient local testing against a dev python backend.
# (Token stays the same; you can run your local backend with the same token value.)
# -----------------------------------------------------------------------------
const PROD_BACKEND_URL := "https://prompt-warrior-2.onrender.com"
## Web builds served from a path containing DEV_PATH_MARKER (e.g. www.rodmel.me/godot-dev/) talk to the
## dev server, which deploys the develop branch. Everything else uses PROD_BACKEND_URL.
const DEV_BACKEND_URL := "https://prompt-warrior-dev.onrender.com"
const DEV_PATH_MARKER := "/godot-dev"  # a path segment: /godot-dev or /godot-dev/... (not /godot-development)
const GAME_CLIENT_TOKEN := "WihoQgMVg62zmfgzgdBByu6J2guObop3LuYY3Llfb0wUlB3KC0BXCoXWEK0dQQbMnEoGlDob0SR"

## Shown when the server refuses for the day (HTTP 429). The client never shows budget or quota figures.
const ASSISTANT_LIMIT_MESSAGE := "The scene assistant is resting for today. Try again tomorrow."
const SPRITE_LIMIT_MESSAGE := "New sprites can't be drawn right now. Try again tomorrow. Existing sprites still show."

@export var backend_url: String = PROD_BACKEND_URL
@export var game_client_token: String = GAME_CLIENT_TOKEN

var session_id: String = ""
## Name typed before a direct start (sent as display_name). Empty: the server picks a default.
var start_display_name := ""
## This player's id in the session (X-Member-Id). "" means the host of an older run.
var member_id: String = ""
## Playtest tags from the page query, cached for the lifetime of the tab so a later
## New Game / Part 2 still attaches them to POST /sessions. Empty when none were given.
var playtest_tags: Dictionary = {}
## Optional ?lock_level= from the page query, cached before join-link handling strips it.
## Empty when absent: the realm picker stays the normal start screen.
var lock_level: String = ""
## Optional ?level= from a persistent-world share link, cached before join-link handling strips it.
var share_level: String = ""
## Optional ?lang= / ?language= from the page query, cached and saved before the start UI.
var page_language: String = ""
## Optional ?resume= from the page query, cached before a locked/share auto-start.
## Persisted only after /start succeeds.
var page_resume: String = ""
## Optional ?world= shard for a persistent realm. Empty keeps the default oakhaven copy.
var page_world: String = ""
var _resume_fallback_attempted := false
var _server_build := ""
var _poll_http: HTTPRequest
var _poll_busy := false
static var _session_file: String = SESSION_FILE
var _pending_starting_level: String = ""
var _pending_play_from_level: String = ""
var _run_ended := false
var _http: HTTPRequest
var _cheat_http: HTTPRequest
var _tools_http: HTTPRequest
var _assistant_http: HTTPRequest
var _pending_request_type: String = ""  # game channel correlation
var _cheat_pending_type: String = ""
var _tools_pending_type: String = ""
var _turn_in_flight := false
## The last successful /level/apply answer ({"mode": "live" | "replace", "applied", "conflicts", "state", ...}).
var last_apply_result: Dictionary = {}
var _game_http_busy := false
var _tools_http_busy := false
var _game_queue: Array = []  # {type, method, endpoint, body}
var _current_game_item: Dictionary = {}
var _resume_pending_id := ""
## Switching persistent characters from Multiplayer settings: keep the live session until /start succeeds.
var resume_switch_in_progress := false
var _resume_switch_old_session := ""
var _resume_switch_old_member := ""
var _resume_switch_code := ""
var _game_retry_attempt := 0
var _tools_queue: Array = []  # debug log and level editor reads; not blocked by a turn

signal sprite_loaded(object_name: String, size: int, image: Image)
## A sprite request failed; it may be retried after `retry_in_sec` (backoff).
signal sprite_failed(object_name: String, size: int, retry_in_sec: float)

const SPRITE_BACKOFF_BASE_SEC := 0.75
const SPRITE_BACKOFF_MAX_SEC := 30.0

# In-flight dedup: key "object:size" -> true while HTTP request is outstanding.
var _pending_sprites: Dictionary = {}
# Exponential backoff after failures: key -> earliest retry time (msec from get_ticks_msec).
var _sprite_backoff_until_msec: Dictionary = {}
var _sprite_fail_count: Dictionary = {}

func _served_from_dev_path() -> bool:
	if not OS.has_feature("web"):
		return false
	var path = JavaScriptBridge.eval("window.location.pathname", true)
	return typeof(path) == TYPE_STRING and is_dev_path(path)


## Whether a URL path is under the dev client, with or without the trailing slash. Pure, for tests.
static func is_dev_path(path: String) -> bool:
	for seg in path.split("/"):
		if seg == DEV_PATH_MARKER.trim_prefix("/"):
			return true
	return false

func _ready() -> void:
	# Read the query before the main scene's join-link handler can strip it.
	_cache_page_query()
	var godot_env := OS.get_environment("GODOT_ENV")
	if godot_env == "development":
		backend_url = "http://127.0.0.1:8765"
	elif _served_from_dev_path():
		backend_url = DEV_BACKEND_URL
		_session_file = DEV_SESSION_FILE

	_http = HTTPRequest.new()
	_http.timeout = GAME_TIMEOUT_SEC
	add_child(_http)
	_http.request_completed.connect(_on_request_completed)

	_cheat_http = HTTPRequest.new()
	_cheat_http.timeout = TOOLS_TIMEOUT_SEC
	add_child(_cheat_http)
	_cheat_http.request_completed.connect(_on_cheat_request_completed)

	_tools_http = HTTPRequest.new()
	_tools_http.timeout = TOOLS_TIMEOUT_SEC
	add_child(_tools_http)
	_tools_http.request_completed.connect(_on_tools_request_completed)

	# Own channel: an assistant reply can take a while and must not hold up editor reads.
	_assistant_http = HTTPRequest.new()
	_assistant_http.timeout = ASSISTANT_TIMEOUT_SEC
	add_child(_assistant_http)
	_assistant_http.request_completed.connect(_on_assistant_request_completed)

	# Own channel for multiplayer polling, so it never waits behind (or delays) a turn.
	_poll_http = HTTPRequest.new()
	_poll_http.timeout = TOOLS_TIMEOUT_SEC
	add_child(_poll_http)
	_poll_http.request_completed.connect(_on_poll_completed)


# ------------------------------------------------------------------
# Public API used by the UI layer
# ------------------------------------------------------------------

func is_turn_busy() -> bool:
	# Only true for actual player turns (command/recompute).
	# Background operations (state refresh, level snapshot, apply) do not count
	# so they don't trigger the "Processing your turn..." message.
	return _turn_in_flight


func create_and_start_session(starting_level: String = "") -> void:
	"""Creates a session, syncs the local level library, then starts the run."""
	close_socket()
	_run_ended = false
	DebugLog.clear()  # the debug log is per run
	_resume_pending_id = ""  # the player chose a new run; ignore a resume still in flight
	# A new adventure replaces the saved run. A guest in a shared session leaves it (the others
	# get the normal leave note) and starts their own session.
	var old_id := session_id if not session_id.is_empty() else saved_session_id()
	if not old_id.is_empty():
		_close_on_server(old_id)
		save_session_id("")
	session_id = ""
	member_id = ""
	_pending_starting_level = starting_level.strip_edges()
	save_session_realm(_pending_starting_level)
	_enqueue_game_request("create", HTTPClient.METHOD_POST, "/sessions", session_create_body())


## Try another persistent resume code without dropping the current session or prefs until /start succeeds.
func switch_persistent_resume(starting_level: String, code: String) -> void:
	close_socket()
	_run_ended = false
	_resume_pending_id = ""
	resume_switch_in_progress = true
	_resume_switch_old_session = session_id if not session_id.is_empty() else saved_session_id()
	_resume_switch_old_member = member_id
	_resume_switch_code = code.strip_edges().to_upper()
	_pending_starting_level = starting_level.strip_edges()
	var body := session_create_body()
	body["resume_code"] = _resume_switch_code
	_enqueue_game_request("create", HTTPClient.METHOD_POST, "/sessions", body)


func _resume_switch_failed(message: String) -> void:
	var failed_id := session_id
	session_id = _resume_switch_old_session
	member_id = _resume_switch_old_member
	resume_switch_in_progress = false
	_resume_switch_code = ""
	_resume_switch_old_session = ""
	_resume_switch_old_member = ""
	if not failed_id.is_empty() and failed_id != session_id:
		_close_on_server(failed_id)
	_update_heartbeat()
	ensure_socket()
	error_occurred.emit(message)


func _resume_switch_succeeded() -> void:
	var old_id := _resume_switch_old_session
	resume_switch_in_progress = false
	_resume_switch_code = ""
	_resume_switch_old_session = ""
	_resume_switch_old_member = ""
	save_session_id(session_id)
	save_member_id(member_id)
	if not old_id.is_empty() and old_id != session_id:
		_close_on_server(old_id)


## Web: snapshot playtest query tags, lock_level, share level, and language once.
## Join-link handling later replaces the URL with the bare path, so a later read would miss them.
func _cache_page_query() -> void:
	playtest_tags = {}
	lock_level = ""
	share_level = ""
	page_language = ""
	page_resume = ""
	page_world = ""
	PlayerPrefs.bind_world("")
	if not OS.has_feature("web"):
		return
	var search = JavaScriptBridge.eval("window.location.search", true)
	var query := "" if search == null else str(search)
	playtest_tags = PlaytestTags.parse_query(query)
	lock_level = LockLevel.from_search(query)
	share_level = MP.level_id_from_search(query)
	page_language = PlayerPrefs.apply_language_from_search(query)
	page_resume = PlayerPrefs.resume_from_search(query)
	page_world = MP.world_from_search(query)
	PlayerPrefs.bind_world(page_world)
	_resume_fallback_attempted = false


## JSON body for POST /sessions: cached playtest tags plus player identity and language.
func session_create_body() -> Dictionary:
	var body := playtest_tags.duplicate()
	body.merge(PlayerPrefs.identity_payload())
	if not _resume_fallback_attempted and not page_resume.strip_edges().is_empty():
		body["resume_code"] = page_resume.strip_edges().to_upper()
	elif _resume_fallback_attempted:
		body["resume_code"] = ""
	_attach_world(body)
	_attach_screen_metrics(body)
	return body


func session_start_body() -> Dictionary:
	var body := PlayerPrefs.identity_payload()
	if not start_display_name.strip_edges().is_empty():
		body["display_name"] = start_display_name.strip_edges()
	if resume_switch_in_progress and not _resume_switch_code.is_empty():
		body["resume_code"] = _resume_switch_code
	elif not _resume_fallback_attempted and not page_resume.strip_edges().is_empty():
		body["resume_code"] = page_resume.strip_edges().to_upper()
	elif _resume_fallback_attempted:
		# Bad URL/saved resume: rejoin with this browser's player_token only.
		body["resume_code"] = ""
	_attach_world(body)
	_attach_screen_metrics(body)
	return body


## Browser viewport, screen size, and devicePixelRatio for the session trajectory log.
func screen_metrics() -> Dictionary:
	var viewport := DisplayServer.window_get_size()
	var screen := DisplayServer.screen_get_size()
	var dpr := float(DisplayServer.screen_get_scale())
	if OS.has_feature("web"):
		var inner_w = JavaScriptBridge.eval("window.innerWidth", true)
		var inner_h = JavaScriptBridge.eval("window.innerHeight", true)
		var screen_w = JavaScriptBridge.eval("window.screen.width", true)
		var screen_h = JavaScriptBridge.eval("window.screen.height", true)
		var ratio = JavaScriptBridge.eval("window.devicePixelRatio", true)
		if typeof(inner_w) in [TYPE_INT, TYPE_FLOAT] and typeof(inner_h) in [TYPE_INT, TYPE_FLOAT]:
			viewport = Vector2i(int(inner_w), int(inner_h))
		if typeof(screen_w) in [TYPE_INT, TYPE_FLOAT] and typeof(screen_h) in [TYPE_INT, TYPE_FLOAT]:
			screen = Vector2i(int(screen_w), int(screen_h))
		if typeof(ratio) in [TYPE_INT, TYPE_FLOAT]:
			dpr = float(ratio)
	return {
		"viewport_width": viewport.x,
		"viewport_height": viewport.y,
		"screen_width": screen.x,
		"screen_height": screen.y,
		"device_pixel_ratio": dpr,
	}


func _attach_screen_metrics(body: Dictionary) -> void:
	body.merge(screen_metrics())


func _attach_world(body: Dictionary) -> void:
	var world := page_world.strip_edges()
	if world.is_empty():
		world = MP.world_from_search(_page_search_for_world())
	if not world.is_empty():
		body["world"] = world


func _page_search_for_world() -> String:
	if not OS.has_feature("web"):
		return ""
	var search = JavaScriptBridge.eval("window.location.search", true)
	return "" if search == null else str(search)


func _header_value(headers: PackedStringArray, name: String) -> String:
	var want := name.to_lower()
	for h in headers:
		var line := str(h)
		var at := line.find(":")
		if at < 0:
			continue
		if line.substr(0, at).strip_edges().to_lower() == want:
			return line.substr(at + 1).strip_edges()
	return ""


func _note_server_build(headers: PackedStringArray) -> void:
	var build := _header_value(headers, "X-Server-Build")
	if build.is_empty():
		return
	if not _server_build.is_empty() and build != _server_build:
		server_build_changed.emit(build)
	_server_build = build


func _strip_resume_query() -> void:
	if not OS.has_feature("web"):
		return
	var search = JavaScriptBridge.eval("window.location.search", true)
	var query := "" if search == null else str(search)
	var q := query.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	var parts: PackedStringArray = []
	if not q.is_empty():
		for part in q.split("&", false):
			if part.is_empty():
				continue
			var kv := part.split("=", true, 1)
			var key := PlayerPrefs.decode_query_value(kv[0]).strip_edges()
			if key == "resume":
				continue
			parts.append(part)
	var next := "" if parts.is_empty() else ("?" + "&".join(parts))
	var path_js := "window.location.pathname + " + JSON.stringify(next)
	JavaScriptBridge.eval("history.replaceState(null, '', %s)" % path_js, true)


func _recover_from_missing_resume(failed_code: String) -> void:
	_resume_fallback_attempted = true
	var failed := failed_code.strip_edges().to_upper()
	var saved := PlayerPrefs.resume_code()
	if saved.is_empty() or saved == failed or saved == page_resume.strip_edges().to_upper():
		PlayerPrefs.clear_resume_code()
	page_resume = ""
	_strip_resume_query()
	notice_occurred.emit("Resume code not found — starting with your browser character")
	if session_id.is_empty():
		return
	var start_path := "/sessions/%s/start" % session_id
	if not _pending_starting_level.is_empty():
		start_path += "?starting_level=%s" % _pending_starting_level.uri_encode()
	_enqueue_game_request("start", HTTPClient.METHOD_POST, start_path, session_start_body())


func save_language(language: String) -> void:
	PlayerPrefs.save_language(language)
	if session_id.is_empty():
		return
	_enqueue_game_request(
		"language",
		HTTPClient.METHOD_POST,
		"/sessions/%s/language" % session_id,
		{"language": language}
	)


## The start screen's patch notes live on the server. A failure is silent (the screen keeps
## the cached copy); a good answer is cached for the next time the server is out of reach.
func fetch_patch_notes() -> void:
	_one_shot_request("/patch-notes", HTTPClient.METHOD_GET, {}, TOOLS_TIMEOUT_SEC,
		func(result: int, code: int, text: String) -> void:
			if result != HTTPRequest.RESULT_SUCCESS or code != 200:
				return
			var json = JSON.parse_string(text)
			if json is Dictionary and not (PatchNotes.parse(json)["entries"] as Array).is_empty():
				PatchNotes.save_cache(json)
				patch_notes_received.emit(json))


func fetch_levels_catalog() -> void:
	_enqueue_game_request("levels_catalog", HTTPClient.METHOD_GET, "/levels/catalog", {})


func ask_assistant(message: String, level: Dictionary, history: Array = []) -> void:
	if session_id.is_empty():
		assistant_failed.emit("No active session.", false)
		return
	var url := backend_url + "/sessions/%s/assistant" % session_id
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header(), "Content-Type: application/json"]
	# The current library, so the assistant edits other levels of the dungeon from their latest versions.
	var body := JSON.stringify({"message": message, "level": level, "history": history, "levels": LevelLibrary.export_for_sync()})
	var err := _assistant_http.request(url, headers, HTTPClient.METHOD_POST, body)
	if err != OK:
		push_warning("assistant request not sent: error %d" % err)
		assistant_failed.emit("The request could not be sent (%s). Try again." % ("another one is still running" if err == ERR_BUSY else "connection problem"), false)


## Turns an /assistant HTTP answer into {"ok": true, "data": {...}} or
## {"ok": false, "message": str, "quota_exhausted": bool}. Pure, for tests.
static func parse_assistant_response(result: int, response_code: int, text: String) -> Dictionary:
	if result != HTTPRequest.RESULT_SUCCESS:
		if result == HTTPRequest.RESULT_TIMEOUT:
			return {"ok": false, "message": "The assistant took too long to answer. Try again.", "quota_exhausted": false}
		return {"ok": false, "message": friendly_transport_error(result), "quota_exhausted": false}
	var json = JSON.parse_string(text)
	if response_code == 200 and json is Dictionary and json.get("reply", "") is String:
		return {"ok": true, "data": json}
	if response_code == 200:
		return {"ok": false, "message": "The assistant's answer could not be read. Try again.", "quota_exhausted": false}
	var detail := ""
	if json is Dictionary:
		var d = json.get("detail", json.get("message", ""))
		if d is String:
			detail = d
	if response_code == 429:
		# No budget or quota wording in the client (Rodrigo, Nov 20): a neutral message instead of the server's.
		return {"ok": false, "message": ASSISTANT_LIMIT_MESSAGE, "quota_exhausted": true}
	if detail.is_empty():
		detail = friendly_http_error(response_code, "The assistant request failed.")
	return {"ok": false, "message": detail, "quota_exhausted": false}


func _on_assistant_request_completed(result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	var parsed := parse_assistant_response(result, response_code, body.get_string_from_utf8())
	if not parsed["ok"]:
		_log_failure("assistant", result, response_code, body.get_string_from_utf8())
	if parsed["ok"]:
		assistant_replied.emit(parsed["data"])
	else:
		assistant_failed.emit(parsed["message"], parsed["quota_exhausted"])


# ------------------------------------------------------------------
# Level editor sprite previews (own HTTPRequest per call; never blocks the game)
# ------------------------------------------------------------------

## Shows (regenerate=false) or redraws (regenerate=true) one object's sprite. Only call this
## from a designer's click: a new image is charged to the sprite preview budget.
## existing_only: the large view wants the existing 256 px image; the server never draws (404 if none).
func request_sprite_preview(object_name: String, description: String, regenerate: bool, sprite_id: String = "", existing_only: bool = false, sprite_style: String = "", fill_cell: bool = false) -> void:
	var body := {"object_name": object_name, "sprite_description": description, "regenerate": regenerate, "sprite_id": sprite_id, "existing_only": existing_only, "fill_cell": fill_cell}
	if not sprite_style.is_empty():
		body["sprite_style"] = sprite_style
	_one_shot_request("/levels/sprite-preview", HTTPClient.METHOD_POST, body, SPRITE_PREVIEW_TIMEOUT_SEC,
		func(result: int, code: int, text: String) -> void:
			var parsed := parse_sprite_preview_response(result, code, text)
			if not parsed["ok"]:
				_log_failure("sprite_preview", result, code, text)
			if parsed["ok"]:
				sprite_preview_received.emit(object_name, parsed["data"])
			else:
				sprite_preview_failed.emit(object_name, parsed["message"], parsed["budget_exhausted"]))


## Free: 64 px sprites that already exist for these objects (name -> object dict).
func fetch_cached_sprites(objects: Dictionary) -> void:
	_one_shot_request("/levels/sprite-preview/cached", HTTPClient.METHOD_POST, {"objects": objects}, 30.0,
		func(result: int, code: int, text: String) -> void:
			var json = JSON.parse_string(text)
			if result == HTTPRequest.RESULT_SUCCESS and code == 200 and json is Dictionary and json.get("sprites") is Dictionary:
				cached_sprites_received.emit(json["sprites"]))


func _one_shot_request(endpoint: String, method: int, body: Dictionary, timeout: float, on_done: Callable) -> void:
	var req := HTTPRequest.new()
	req.timeout = timeout
	add_child(req)
	req.request_completed.connect(
		func(result: int, code: int, _h: PackedStringArray, raw: PackedByteArray) -> void:
			req.queue_free()
			on_done.call(result, code, raw.get_string_from_utf8()),
		CONNECT_ONE_SHOT
	)
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header(), "Content-Type: application/json"]
	var payload := "" if method == HTTPClient.METHOD_GET else JSON.stringify(body)
	var err := req.request(backend_url + endpoint, headers, method, payload)
	if err != OK:
		req.queue_free()
		on_done.call(HTTPRequest.RESULT_CANT_CONNECT, 0, "")


## {"ok": true, "data": {...}} or {"ok": false, "message", "budget_exhausted"}. Pure, for tests.
static func parse_sprite_preview_response(result: int, response_code: int, text: String) -> Dictionary:
	if result != HTTPRequest.RESULT_SUCCESS:
		var msg := "Drawing the sprite took too long. Try again." if result == HTTPRequest.RESULT_TIMEOUT else friendly_transport_error(result)
		return {"ok": false, "message": msg, "budget_exhausted": false}
	var json = JSON.parse_string(text)
	if response_code == 200 and json is Dictionary and str(json.get("image_png_b64", "")) != "":
		return {"ok": true, "data": json}
	if response_code == 200:
		return {"ok": false, "message": "The sprite came back unreadable. Try again.", "budget_exhausted": false}
	var detail := ""
	if json is Dictionary and json.get("detail") is String and response_code < 500:
		detail = json["detail"]
	if detail.is_empty():
		detail = friendly_http_error(response_code, "The sprite request failed.")
	if response_code == 429:
		return {"ok": false, "message": SPRITE_LIMIT_MESSAGE, "budget_exhausted": true}
	return {"ok": false, "message": detail, "budget_exhausted": false}


## Ask which Entrypoint level starts the dungeon containing `level_name` ("Play from start").
## Sends only the library fields the server reads (Entrypoint and Behaviors). No session needed.
func resolve_play_from_start(level_name: String, last_entrypoint: String = "") -> void:
	var levels := {}
	var library := LevelLibrary.export_for_sync()
	for lib_name in library.keys():
		var data = library[lib_name]
		if data is Dictionary:
			var behaviors = data.get("Behaviors", {})
			if behaviors is Dictionary:
				behaviors = LevelData.behaviors_as_text(behaviors)
			levels[lib_name] = {"Entrypoint": bool(data.get("Entrypoint", false)), "Behaviors": behaviors}
	_pending_play_from_level = level_name
	_enqueue_tools_request(
		"play_from_start",
		HTTPClient.METHOD_POST,
		"/levels/play-from-start",
		{"level": level_name, "levels": levels, "last_entrypoint": last_entrypoint}
	)


func send_player_command(text: String, continue_chain: bool = false) -> void:
	"""Send a normal game command. This is the primary gameplay action.
	continue_chain: play the next tick of the server's pending chain (tick-chain mode)."""
	if session_id.is_empty():
		error_occurred.emit("No active session. Create one first.")
		return

	if _run_ended:
		return

	if _turn_in_flight or (_game_http_busy and _pending_request_type in ["command", "recompute", "start"]):
		# A turn (or initial start) is still being processed — ignore duplicate submit.
		return

	_turn_in_flight = true
	thinking_changed.emit(true)
	var request_id := "%d-%d" % [Time.get_unix_time_from_system() * 1000, randi()]
	var body := {"command": text.substr(0, 4000), "request_id": request_id, "background_chain": true}
	if continue_chain:
		body["continue_chain"] = true
	_enqueue_game_request("command", HTTPClient.METHOD_POST, "/sessions/%s/command" % session_id, body)
	_start_narration_stream(request_id)


## Tell the server the player paused ("pause") or stopped ("stop") the chain, so it does not keep
## playing it in the background (it does that when this tab stops asking for ticks). Best effort:
## a failure is silent.
func hold_chain(action: String) -> void:
	if session_id.is_empty():
		return
	_enqueue_tools_request("chain_hold", HTTPClient.METHOD_POST, "/sessions/%s/chain" % session_id, {"action": action})


func send_player_step(direction: Array) -> void:
	"""Send an instant one-tile step in Timeline primitives mode (no model call)."""
	if session_id.is_empty() or _run_ended:
		return
	_enqueue_tools_request("step", HTTPClient.METHOD_POST, "/sessions/%s/step" % session_id, {"direction": direction})


const NarrationStream := preload("res://scripts/narration_stream.gd")
var _narration_stream: Node = null


func _start_narration_stream(request_id: String) -> void:
	if _narration_stream == null:
		_narration_stream = NarrationStream.new()
		add_child(_narration_stream)
		_narration_stream.text_received.connect(func(t: String) -> void:
			if _turn_in_flight:
				narration_streamed.emit(t))
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	_narration_stream.start(backend_url, session_id, request_id, headers)


func _stop_narration_stream() -> void:
	if _narration_stream != null:
		_narration_stream.stop()


func recompute_last_turn() -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return

	if _run_ended:
		return

	if _turn_in_flight:
		return

	_turn_in_flight = true
	thinking_changed.emit(true)
	_enqueue_game_request("recompute", HTTPClient.METHOD_POST, "/sessions/%s/recompute" % session_id, {})


func refresh_state() -> void:
	if session_id.is_empty():
		return
	_enqueue_game_request("state", HTTPClient.METHOD_GET, "/sessions/%s/state" % session_id, {})


func fetch_level_snapshot() -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	_enqueue_tools_request("level_snapshot", HTTPClient.METHOD_GET, "/sessions/%s/level-snapshot" % session_id, {})


func validate_level_behaviors(behaviors: Dictionary) -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	_enqueue_tools_request("level_validate", HTTPClient.METHOD_POST, "/sessions/%s/level/validate" % session_id, {"behaviors": LevelData.behaviors_as_text(behaviors)})


func apply_level(level_data: Dictionary) -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	# A save writes the session. Keep it behind the turn so the two writes cannot cross.
	_enqueue_game_request("level_apply", HTTPClient.METHOD_POST, "/sessions/%s/level/apply" % session_id, level_data)


# ------------------------------------------------------------------
# Cheat mode — behaviors editor (separate HTTP channel)
# ------------------------------------------------------------------

func fetch_behaviors() -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	_cheat_pending_type = "behaviors_get"
	_cheat_send_get("/sessions/%s/behaviors" % session_id)


func update_behaviors(behaviors: Dictionary) -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	_cheat_pending_type = "behaviors_put"
	_cheat_send_put("/sessions/%s/behaviors" % session_id, {"behaviors": behaviors})


func reset_behaviors() -> void:
	if session_id.is_empty():
		error_occurred.emit("No active session.")
		return
	_cheat_pending_type = "behaviors_reset"
	_cheat_send_post("/sessions/%s/behaviors/reset" % session_id, {})


# ------------------------------------------------------------------
# Sprite image fetching (real Grok Imagine pipeline)
# ------------------------------------------------------------------

func _sprite_request_key(object_name: String, size: int) -> String:
	return "%s:%d" % [object_name, size]


func is_sprite_fetch_blocked(object_name: String, size: int) -> bool:
	var key := _sprite_request_key(object_name, size)
	if _pending_sprites.get(key, false):
		return true
	var until_msec: int = _sprite_backoff_until_msec.get(key, 0)
	return Time.get_ticks_msec() < until_msec


func fetch_sprite(sprite_url: String, object_name: String, size: int) -> void:
	if sprite_url.is_empty():
		return

	if is_sprite_fetch_blocked(object_name, size):
		return

	var key := _sprite_request_key(object_name, size)
	_pending_sprites[key] = true

	var full_url = backend_url + sprite_url
	var req := HTTPRequest.new()
	add_child(req)
	req.request_completed.connect(
		_on_sprite_request_completed.bind(object_name, size, req),
		CONNECT_ONE_SHOT
	)
	var headers := ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var err := req.request(full_url, headers, HTTPClient.METHOD_GET)
	if err != OK:
		_pending_sprites.erase(key)
		_apply_sprite_backoff(key)
		req.queue_free()
		push_error("BackendClient: failed to queue sprite request for %s (%dpx): %s" % [object_name, size, str(err)])


func _apply_sprite_backoff(key: String) -> void:
	var fails: int = int(_sprite_fail_count.get(key, 0)) + 1
	_sprite_fail_count[key] = fails
	var delay_sec := minf(SPRITE_BACKOFF_MAX_SEC, SPRITE_BACKOFF_BASE_SEC * pow(2.0, fails - 1))
	_sprite_backoff_until_msec[key] = Time.get_ticks_msec() + int(delay_sec * 1000.0)


# ------------------------------------------------------------------
# Low-level HTTP — game channel (serialized via queue)
# ------------------------------------------------------------------

func _enqueue_game_request(req_type: String, method: int, endpoint: String, body: Dictionary = {}) -> void:
	_game_queue.append({
		"type": req_type,
		"method": method,
		"endpoint": endpoint,
		"body": body,
	})
	_pump_game_queue()


func _pump_game_queue() -> void:
	if _game_http_busy or _game_queue.is_empty():
		return

	var item: Dictionary = _game_queue.pop_front()
	_current_game_item = item
	_pending_request_type = str(item.get("type", ""))
	var method: int = int(item.get("method", HTTPClient.METHOD_GET))
	var endpoint: String = str(item.get("endpoint", ""))
	var body: Dictionary = item.get("body", {})

	var url = backend_url + endpoint
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var err: Error = OK

	_game_http_busy = true

	if method == HTTPClient.METHOD_GET:
		err = _http.request(url, headers, HTTPClient.METHOD_GET)
	elif method == HTTPClient.METHOD_PUT:
		headers.append("Content-Type: application/json")
		err = _http.request(url, headers, HTTPClient.METHOD_PUT, JSON.stringify(body))
	else:
		headers.append("Content-Type: application/json")
		err = _http.request(url, headers, HTTPClient.METHOD_POST, JSON.stringify(body))

	if err != OK:
		_game_http_busy = false
		if err == ERR_BUSY:
			# Re-queue at front — HTTPRequest can report busy briefly after completion.
			_game_queue.push_front(item)
			call_deferred("_pump_game_queue")
			return
		_on_game_request_failed(err)


func _finish_game_request(req_type: String) -> void:
	_game_http_busy = false
	_clear_turn_thinking_if_needed(req_type)
	_pump_game_queue()


func _enqueue_tools_request(req_type: String, method: int, endpoint: String, body: Dictionary = {}) -> void:
	_tools_queue.append({
		"type": req_type,
		"method": method,
		"endpoint": endpoint,
		"body": body,
	})
	_pump_tools_queue()


func _pump_tools_queue() -> void:
	if _tools_http_busy or _tools_queue.is_empty():
		return
	var item: Dictionary = _tools_queue.pop_front()
	_tools_pending_type = str(item.get("type", ""))
	var method: int = int(item.get("method", HTTPClient.METHOD_GET))
	var endpoint: String = str(item.get("endpoint", ""))
	var body: Dictionary = item.get("body", {})
	var url = backend_url + endpoint
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var err: Error = OK
	var silent: bool = _tools_pending_type in ["chain_hold", "step"]
	_tools_http_busy = true
	if method == HTTPClient.METHOD_GET:
		err = _tools_http.request(url, headers, HTTPClient.METHOD_GET)
	else:
		headers.append("Content-Type: application/json")
		err = _tools_http.request(url, headers, HTTPClient.METHOD_POST, JSON.stringify(body))
	if err != OK:
		_tools_http_busy = false
		if err == ERR_BUSY:
			_tools_queue.push_front(item)
			call_deferred("_pump_tools_queue")
			return
		_tools_pending_type = ""
		if not silent:
			error_occurred.emit("Game request failed: " + str(err))


func _finish_tools_request() -> void:
	_tools_http_busy = false
	_tools_pending_type = ""
	_pump_tools_queue()


func _on_game_request_failed(err: Error) -> void:
	var req_type := _pending_request_type
	_pending_request_type = ""
	_finish_game_request(req_type)
	var failed := "Game request failed: server channel busy. Try again." if err == ERR_BUSY else ("Game request failed: " + str(err))
	if resume_switch_in_progress:
		_resume_switch_failed(failed)
		return
	if err == ERR_BUSY:
		error_occurred.emit("Game request failed: server channel busy. Try again.")
	else:
		error_occurred.emit("Game request failed: " + str(err))


func _clear_turn_thinking_if_needed(completed_type: String) -> void:
	if _turn_in_flight and completed_type in ["command", "recompute"]:
		_stop_narration_stream()
		_turn_in_flight = false
		thinking_changed.emit(false)


# ------------------------------------------------------------------
# Low-level HTTP — cheat channel
# ------------------------------------------------------------------

func _cheat_send_get(endpoint: String) -> void:
	var url = backend_url + endpoint
	var headers := ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var err := _cheat_http.request(url, headers, HTTPClient.METHOD_GET)
	if err != OK:
		_on_cheat_request_failed(err)


func _cheat_send_post(endpoint: String, body: Dictionary) -> void:
	var url = backend_url + endpoint
	var headers := ["Content-Type: application/json", "X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var json_body = JSON.stringify(body)
	var err := _cheat_http.request(url, headers, HTTPClient.METHOD_POST, json_body)
	if err != OK:
		_on_cheat_request_failed(err)


func _cheat_send_put(endpoint: String, body: Dictionary) -> void:
	var url = backend_url + endpoint
	var headers := ["Content-Type: application/json", "X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	var json_body = JSON.stringify(body)
	var err := _cheat_http.request(url, headers, HTTPClient.METHOD_PUT, json_body)
	if err != OK:
		_on_cheat_request_failed(err)


func _on_cheat_request_failed(err: Error) -> void:
	_cheat_pending_type = ""
	if err == ERR_BUSY:
		error_occurred.emit("Cheat mode request failed: channel busy. Try again.")
	else:
		error_occurred.emit("Cheat mode request failed: " + str(err))


func _cheat_mode_error_message(response_code: int, json: Variant, raw_text: String) -> String:
	if response_code == 403:
		return "Cheat mode is disabled on this server."
	if response_code == 422 and json is Dictionary:
		var detail = json.get("detail", "")
		if detail is String and not detail.is_empty():
			return detail
	if response_code == 503:
		return "Content safety check unavailable. Try again."
	if json is Dictionary and json.has("detail"):
		var detail = json.get("detail", "")
		if detail is String and not detail.is_empty():
			return detail
	return "Behaviors request failed (HTTP %d): %s" % [response_code, raw_text.substr(0, 200)]


func _on_tools_request_completed(result: int, response_code: int, headers: PackedStringArray, body: PackedByteArray) -> void:
	var req_type := _tools_pending_type
	_finish_tools_request()
	if req_type == "chain_hold":
		return  # best effort, nothing to show
	if req_type == "step":
		if result == HTTPRequest.RESULT_SUCCESS and response_code == 200:
			var parsed_step = JSON.parse_string(body.get_string_from_utf8())
			if parsed_step is Dictionary:
				state_received.emit(parsed_step)
		return
	if req_type == "play_from_start":
		# Never an error popup: the editor falls back to the local entrypoint list.
		var parsed = JSON.parse_string(body.get_string_from_utf8()) if result == HTTPRequest.RESULT_SUCCESS else null
		var out := {"ok": false, "level": _pending_play_from_level, "entrypoints": [], "candidates": []}
		if response_code == 200 and parsed is Dictionary:
			out = parsed.duplicate()
			out["ok"] = true
			out["level"] = _pending_play_from_level
		play_from_start_resolved.emit(out)
		return
	if result != HTTPRequest.RESULT_SUCCESS:
		_log_failure(req_type, result, response_code, "")
		error_occurred.emit(friendly_transport_error(result))
		return
	var json = JSON.parse_string(body.get_string_from_utf8())
	if response_code >= 400 and response_code != 422 and response_code != 400:
		_log_failure(req_type, result, response_code, body.get_string_from_utf8())
	if req_type == "level_snapshot":
		if response_code == 200 and json is Dictionary:
			level_snapshot_received.emit(json)
		else:
			error_occurred.emit(friendly_http_error(response_code, "Loading the current level failed."))
		return
	if req_type == "level_validate":
		if response_code == 200 and json is Dictionary:
			level_validate_approved.emit()
			return
		if response_code == 422 and json is Dictionary:
			level_validate_rejected.emit(str(json.get("detail", "Behaviors rejected.")))
			return
		if response_code == 400 and json is Dictionary:
			error_occurred.emit(str(json.get("detail", "Validation failed.")))
			return
		error_occurred.emit(friendly_http_error(response_code, "The content check failed."))
		return


func _on_cheat_request_completed(result: int, response_code: int, headers: PackedStringArray, body: PackedByteArray) -> void:
	var req_type := _cheat_pending_type
	_cheat_pending_type = ""

	if result != HTTPRequest.RESULT_SUCCESS:
		error_occurred.emit("Cheat mode HTTP request failed: " + str(result))
		return

	var text = body.get_string_from_utf8()
	var json = JSON.parse_string(text)

	if response_code == 200 and json is Dictionary and json.has("behaviors"):
		if req_type == "behaviors_put":
			behaviors_updated.emit(json)
		else:
			behaviors_received.emit(json)
		return

	if response_code == 422 and json is Dictionary:
		var detail: String = str(json.get("detail", "Proposed behaviors were rejected."))
		behaviors_rejected.emit(detail)
		return

	error_occurred.emit(_cheat_mode_error_message(response_code, json, text))


func _on_request_completed(result: int, response_code: int, headers: PackedStringArray, body: PackedByteArray) -> void:
	_note_server_build(headers)
	var req_type := _pending_request_type

	if should_retry(req_type, result, response_code) and _game_retry_attempt < RETRY_MAX_ATTEMPTS:
		_retry_current_game_request()
		return
	if _game_retry_attempt > 0:
		_game_retry_attempt = 0
		reconnecting.emit(false)

	if response_code == 426:
		_pending_request_type = ""
		_finish_game_request(req_type)
		_handle_update_required()
		return

	if req_type == "resume":
		_pending_request_type = ""
		_finish_game_request(req_type)
		_on_resume_completed(result, response_code, body.get_string_from_utf8())
		return

	if req_type == "resume_check":
		_pending_request_type = ""
		_finish_game_request(req_type)
		_on_resume_check_completed(result, response_code, body.get_string_from_utf8())
		return

	if result != HTTPRequest.RESULT_SUCCESS:
		_pending_request_type = ""
		_finish_game_request(req_type)
		_log_failure(req_type, result, response_code, "")
		if resume_switch_in_progress:
			_resume_switch_failed(friendly_transport_error(result))
			return
		error_occurred.emit(friendly_transport_error(result))
		return

	var text = body.get_string_from_utf8()

	if response_code == 204:
		_pending_request_type = ""
		_finish_game_request(req_type)
		return

	var json = JSON.parse_string(text)

	if json == null:
		_pending_request_type = ""
		_finish_game_request(req_type)
		_log_failure(req_type, result, response_code, text)
		var unread := friendly_http_error(response_code, "The server's answer could not be read.") if response_code >= 400 else "The server's answer could not be read. Try again."
		if resume_switch_in_progress:
			_resume_switch_failed(unread)
			return
		error_occurred.emit(unread)
		return

	if req_type == "join":
		_pending_request_type = ""
		_finish_game_request(req_type)
		if response_code == 200 and json is Dictionary and json.has("member_id"):
			member_id = str(json["member_id"])
			# A shared persistent world gives the invitee their own player session.
			var joined_id := str(json.get("session_id", "")).strip_edges()
			if not joined_id.is_empty():
				session_id = joined_id
			save_session_id(session_id)
			save_member_id(member_id)
			_update_heartbeat()
			session_resumed.emit()
			var joined_state = json.get("state", {})
			if joined_state is Dictionary:
				DebugLog.take_from_state(joined_state)
				state_received.emit(joined_state)
		else:
			session_id = ""
			member_id = ""
			var join_detail := "Could not join that game (HTTP %d)." % response_code
			if json is Dictionary and json.has("detail"):
				join_detail = str(json["detail"])
			error_occurred.emit(join_detail)
		return

	if req_type == "create" and json is Dictionary and json.has("session_id"):
		session_id = json["session_id"]
		member_id = str(json.get("member_id", ""))
		if not resume_switch_in_progress:
			save_session_id(session_id)
			save_member_id(member_id)
		_update_heartbeat()
		_pending_request_type = ""
		_game_http_busy = false
		var library := LevelLibrary.export_for_sync()
		_enqueue_game_request(
			"levels_sync",
			HTTPClient.METHOD_POST,
			"/sessions/%s/levels/sync" % session_id,
			{"levels": library}
		)
		return

	if req_type == "levels_catalog":
		_pending_request_type = ""
		_finish_game_request("levels_catalog")
		if response_code == 200 and json is Dictionary:
			var levels: Array = json.get("levels", [])
			catalog_received.emit(levels)
		else:
			var detail := "Failed to load level catalog (HTTP %d)." % response_code
			if json is Dictionary:
				detail = str(json.get("detail", detail))
			error_occurred.emit(detail)
		return

	if req_type == "levels_sync":
		_pending_request_type = ""
		_finish_game_request("levels_sync")
		if response_code != 200 and response_code != 404:
			var sync_detail := "Failed to sync level library (HTTP %d)." % response_code
			if resume_switch_in_progress:
				_resume_switch_failed(sync_detail)
				return
			error_occurred.emit(sync_detail)
			return
		# 404 = legacy backend without /levels/sync — continue to /start.
		var start_path := "/sessions/%s/start" % session_id
		if not _pending_starting_level.is_empty():
			start_path += "?starting_level=%s" % _pending_starting_level.uri_encode()
		_enqueue_game_request("start", HTTPClient.METHOD_POST, start_path, session_start_body())
		return

	_pending_request_type = ""
	_finish_game_request(req_type)

	if req_type == "language":
		if response_code == 200 and json is Dictionary:
			if json.has("language") and str(json.get("language", "")).strip_edges() != "":
				PlayerPrefs.save_language(str(json.get("language")))
			language_updated.emit(json)
			return
		_log_failure(req_type, result, response_code, text)
		error_occurred.emit(friendly_http_error(response_code, "Changing language failed."))
		return

	if req_type == "level_apply":
		if response_code == 200:
			last_apply_result = json if json is Dictionary else {}
			level_applied.emit()
			return
		if response_code == 400 or response_code == 409 or response_code == 422:
			var detail := "Validation failed."
			if json is Dictionary:
				detail = str(json.get("detail", json.get("error", "Validation failed.")))
			level_apply_rejected.emit(detail)
			return
		_log_failure(req_type, result, response_code, text)
		error_occurred.emit(friendly_http_error(response_code, "Applying the level failed."))
		return

	if response_code >= 400:
		_log_failure(req_type, result, response_code, text)
		var detail := ""
		if json is Dictionary and response_code < 500 and response_code != 429:
			detail = str(json.get("detail", json.get("error", "")))
		var message := detail if not detail.is_empty() else friendly_http_error(response_code, "The request failed.")
		if resume_switch_in_progress:
			_resume_switch_failed(message)
			return
		if req_type == "start" and response_code == 404 and message.findn("Resume code not found") >= 0 and not _resume_fallback_attempted:
			var failed := page_resume
			if failed.strip_edges().is_empty():
				failed = PlayerPrefs.resume_code()
			_recover_from_missing_resume(failed)
			return
		error_occurred.emit(message)
		return

	if json is Dictionary:
		DebugLog.take_from_state(json)  # this run's own model calls; kept in the browser
	if json is Dictionary and (json.has("narrative") or json.has("grid")):
		_update_run_ended_from_state(json)
		if json.has("persistent_world") and str(json.get("persistent_world", "")).strip_edges() != "":
			var is_shared: bool = bool(json.get("persistent_world_shared", true))
			if is_shared or not page_world.strip_edges().is_empty():
				PlayerPrefs.bind_world(MP.share_world_param(page_world, str(json.get("persistent_world"))))
			else:
				PlayerPrefs.bind_world("")
		if json.has("player_token") and str(json.get("player_token", "")).strip_edges() != "":
			PlayerPrefs.save_player_token(str(json.get("player_token")))
		if json.has("resume_code") and str(json.get("resume_code", "")).strip_edges() != "":
			PlayerPrefs.save_resume_code(str(json.get("resume_code")))
			page_resume = ""
			_resume_fallback_attempted = false
		if json.has("language") and str(json.get("language", "")).strip_edges() != "":
			PlayerPrefs.save_language(str(json.get("language")))
		if resume_switch_in_progress:
			_resume_switch_succeeded()
		state_received.emit(json)
	elif json is Dictionary:
		_update_run_ended_from_state(json)
		state_received.emit(json)


func _update_run_ended_from_state(state: Dictionary) -> void:
	if state.get("has_ended") and (state.get("has_won") or state.get("has_lost")):
		_run_ended = true
		save_session_id("")  # nothing to resume after a reload


# ------------------------------------------------------------------
# Riding out server restarts (deploys), resuming after a reload, updates
# ------------------------------------------------------------------

## True when a failed game request should be resent: no answer at all, or the server (or
## Render's proxy) says it is restarting. Pure, for tests.
static func should_retry(req_type: String, result: int, response_code: int) -> bool:
	if not RETRYABLE_TYPES.has(req_type):
		return false
	if result != HTTPRequest.RESULT_SUCCESS:
		return result != HTTPRequest.RESULT_TIMEOUT or req_type != "command"
	return response_code in [502, 503, 504]


## Seconds before retry number `attempt` (0-based): 1, 2, 4, 8, then 10. Pure, for tests.
static func retry_delay_sec(attempt: int) -> float:
	return minf(pow(2.0, float(attempt)), RETRY_MAX_DELAY_SEC)


func _retry_current_game_request() -> void:
	var item := _current_game_item
	var delay := retry_delay_sec(_game_retry_attempt)
	if _game_retry_attempt == 0:
		reconnecting.emit(true)
	_game_retry_attempt += 1
	push_warning("[http] %s: server unreachable, retry %d in %.0fs" % [_pending_request_type, _game_retry_attempt, delay])
	await get_tree().create_timer(delay).timeout
	_game_http_busy = false
	_game_queue.push_front(item)
	_pump_game_queue()


static func save_session_id(id: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(_session_file)
	cfg.set_value("session", "id", id)
	if id.is_empty():
		cfg.set_value("session", "realm", "")
		cfg.set_value("session", "member", "")
	cfg.save(_session_file)


static func save_member_id(id: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(_session_file)
	cfg.set_value("session", "member", id)
	cfg.save(_session_file)


## The name this player last used in a shared game (offered again in the join dialog).
static func save_player_name(player_name: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(_session_file)
	cfg.set_value("player", "name", player_name)
	cfg.save(_session_file)


static func saved_player_name() -> String:
	var cfg := ConfigFile.new()
	if cfg.load(_session_file) != OK:
		return ""
	return str(cfg.get_value("player", "name", ""))


static func saved_member_id() -> String:
	var cfg := ConfigFile.new()
	if cfg.load(_session_file) != OK:
		return ""
	return str(cfg.get_value("session", "member", ""))


## Web only: a small JavaScript heartbeat tells the server this tab is still open, also while
## the tab is hidden (the engine's loop stops then, browser timers keep running, slower). The
## server plays background and multiplayer ticks only while a tab is around.
const HEARTBEAT_MS := 5000


func _update_heartbeat() -> void:
	if not OS.has_feature("web"):
		return
	var url := "" if session_id.is_empty() else backend_url + "/sessions/%s/presence" % session_id
	var cfg := JSON.stringify({"url": url, "token": game_client_token, "member": member_id, "protocol": PROTOCOL_HEADER.get_slice(": ", 1)})
	JavaScriptBridge.eval("""
(function () {
	window.__pwBeatCfg = %s;
	if (window.__pwBeat) return;
	window.__pwBeat = setInterval(function () {
		var c = window.__pwBeatCfg;
		if (!c || !c.url) return;
		fetch(c.url, {cache: 'no-store', headers: {'X-Game-Token': c.token, 'X-Client-Protocol': c.protocol, 'X-Member-Id': c.member}}).catch(function () {});
	}, %d);
})();
""" % [cfg, HEARTBEAT_MS], true)


## Who this client is in the session. Empty means the host (single player, older runs).
func _member_header() -> String:
	return "X-Member-Id: " + member_id


## Opens a friend's game from an invite link: joins as a new player, then behaves like Continue
## (session_resumed, then state_received). Errors come back on error_occurred.
func join_session(id: String, player_name: String) -> void:
	close_socket()
	_run_ended = false
	DebugLog.clear()
	_resume_pending_id = ""
	var old_id := saved_session_id()
	if not old_id.is_empty() and old_id != id:
		_close_on_server(old_id)
	# Back in the same game (tab closed and reopened): ask for the earlier seat and body.
	var earlier_member := saved_member_id() if old_id == id else ""
	session_id = id
	member_id = ""
	save_session_id("")
	save_session_realm("")
	_enqueue_game_request("join", HTTPClient.METHOD_POST, "/sessions/%s/join" % id, {"name": player_name, "member_id": earlier_member})


## Saves this player's display name in the session (shown to the other player and the model).
## Marks this persistent world shared on the server so others can join via its link.
func enable_world_sharing() -> void:
	if session_id.is_empty():
		return
	_one_shot_request("/sessions/%s/share" % session_id, HTTPClient.METHOD_POST, {}, TOOLS_TIMEOUT_SEC,
		func(result: int, code: int, text: String) -> void:
			var json = JSON.parse_string(text)
			if result == HTTPRequest.RESULT_SUCCESS and code == 200 and json is Dictionary:
				world_shared.emit(str(json.get("persistent_world", "")))
			else:
				error_occurred.emit("Could not enable world sharing."))


func set_member_name(player_name: String) -> void:
	if session_id.is_empty():
		return
	_one_shot_request("/sessions/%s/name" % session_id, HTTPClient.METHOD_POST, {"name": player_name}, TOOLS_TIMEOUT_SEC,
		func(result: int, code: int, text: String) -> void:
			var json = JSON.parse_string(text)
			if result == HTTPRequest.RESULT_SUCCESS and code == 200 and json is Dictionary:
				member_name_saved.emit(str(json.get("name", player_name)))
			else:
				var detail := "Could not save the name."
				if json is Dictionary and json.has("detail"):
					detail = str(json["detail"])
				error_occurred.emit(detail))


## Saves this seat's hotkey slots on the server (or resets them to the realm's defaults).
func save_hotkeys(slots: Array, reset: bool = false) -> void:
	if session_id.is_empty():
		return
	_one_shot_request("/sessions/%s/hotkeys" % session_id, HTTPClient.METHOD_POST, {"slots": slots, "reset": reset}, TOOLS_TIMEOUT_SEC,
		func(result: int, code: int, text: String) -> void:
			var json = JSON.parse_string(text)
			if result == HTTPRequest.RESULT_SUCCESS and code == 200 and json is Dictionary and json.get("hotkeys") is Array:
				hotkeys_saved.emit(json["hotkeys"])
			else:
				error_occurred.emit("Could not save the hotkeys."))


## Playing together: reads /state on its own channel. Answers with poll_received, or
## session_gone when the run no longer exists. Skips when a poll is still in flight.
func poll_state() -> void:
	if session_id.is_empty() or _poll_busy or _poll_http == null:
		return
	var headers: PackedStringArray = ["X-Game-Token: " + game_client_token, PROTOCOL_HEADER, _member_header()]
	_poll_busy = true
	if _poll_http.request(backend_url + "/sessions/%s/state" % session_id, headers, HTTPClient.METHOD_GET) != OK:
		_poll_busy = false


func _on_poll_completed(result: int, response_code: int, headers: PackedStringArray, body: PackedByteArray) -> void:
	_poll_busy = false
	_note_server_build(headers)
	if result != HTTPRequest.RESULT_SUCCESS or session_id.is_empty():
		return
	if response_code == 404 or response_code == 403:
		if response_code == 404:
			var realm := lock_level if not lock_level.is_empty() else share_level
			if realm.is_empty():
				realm = saved_session_realm()
			if not realm.is_empty() and (not lock_level.is_empty() or not share_level.is_empty() or realm.begins_with("10_oakhaven") or realm.begins_with("oakhaven")):
				create_and_start_session(realm)
				return
		session_gone.emit("This game has ended: the host left or it expired." if response_code == 404 else "You are no longer a player in this game.")
		return
	if response_code != 200:
		return
	var json = JSON.parse_string(body.get_string_from_utf8())
	if json is Dictionary:
		DebugLog.take_from_state(json)  # server-played and merged ticks reach the debug panel too
		poll_received.emit(json)


## The realm (starting entrypoint) the saved run began in; the start card offers Continue only
## for that realm. "" means unknown (a run saved before this was recorded).
static func save_session_realm(realm: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(_session_file)
	cfg.set_value("session", "realm", realm)
	cfg.save(_session_file)


static func saved_session_realm() -> String:
	var cfg := ConfigFile.new()
	if cfg.load(_session_file) != OK:
		return ""
	return str(cfg.get_value("session", "realm", ""))


static func saved_session_id() -> String:
	var cfg := ConfigFile.new()
	if cfg.load(_session_file) != OK:
		return ""
	return str(cfg.get_value("session", "id", ""))


## Main screen: asks the server whether the saved run still exists. Answers with
## saved_session_checked (right away when nothing is saved). Never jumps into the run.
func check_saved_session() -> void:
	var id := saved_session_id()
	if id.is_empty():
		saved_session_checked.emit(false)
		return
	member_id = saved_member_id()
	_enqueue_game_request("resume_check", HTTPClient.METHOD_GET, "/sessions/%s/state" % id, {})


static func _is_continuable(result: int, response_code: int, json: Variant) -> bool:
	if result != HTTPRequest.RESULT_SUCCESS or response_code != 200 or not (json is Dictionary):
		return false
	return not (json.get("has_ended") and (json.get("has_won") or json.get("has_lost")))


func _on_resume_check_completed(result: int, response_code: int, text: String) -> void:
	# A new adventure may have replaced the saved run while this was in flight.
	var available := _is_continuable(result, response_code, JSON.parse_string(text)) and not saved_session_id().is_empty()
	if not available and (response_code == 404 or response_code == 200):
		save_session_id("")  # expired or finished on the server
	saved_session_checked.emit(available)


## The player left the run (main menu, quit): forget it here and tell the server it can drop it.
func leave_session() -> void:
	close_socket()
	var id := session_id if not session_id.is_empty() else saved_session_id()
	session_id = ""
	_run_ended = false
	_resume_pending_id = ""
	save_session_id("")
	if not id.is_empty():
		_close_on_server(id)  # a guest's close only leaves; the host's game goes on
	member_id = ""
	_update_heartbeat()


func _close_on_server(id: String) -> void:
	_one_shot_request("/sessions/%s/close" % id, HTTPClient.METHOD_POST, {}, TOOLS_TIMEOUT_SEC,
		func(_result: int, _code: int, _text: String) -> void: pass)


func _notification(what: int) -> void:
	# Quitting the desktop build. (On web, closing and reloading the tab look the same, so the
	# saved run is kept and the main screen offers Continue.)
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		leave_session()


## "Continue run": loads the saved run. Returns false if there is none.
## On success emits session_resumed, then state_received; otherwise forgets the saved id.
func resume_saved_session() -> bool:
	var id := saved_session_id()
	if id.is_empty():
		return false
	session_id = id
	member_id = saved_member_id()
	_run_ended = false
	_resume_pending_id = id
	_update_heartbeat()
	_enqueue_game_request("resume", HTTPClient.METHOD_GET, "/sessions/%s/state" % id, {})
	return true


func _on_resume_completed(result: int, response_code: int, text: String) -> void:
	if _resume_pending_id.is_empty():
		return
	_resume_pending_id = ""
	var json = JSON.parse_string(text)
	if _is_continuable(result, response_code, json):
		session_resumed.emit()
		if json is Dictionary:
			DebugLog.take_from_state(json)
		state_received.emit(json)
		return
	if response_code == 404 or response_code == 200:
		save_session_id("")  # expired or finished: start fresh next time
	session_id = ""
	saved_session_checked.emit(false)
	error_occurred.emit("That run can't be continued right now." if saved_session_id() != "" else "That run has ended or expired. Start a new adventure.")


## The server no longer supports this client: reload to get the new build (at most once
## every RELOAD_GUARD_SEC, so a stale cache cannot loop). The saved session resumes after it.
func _handle_update_required() -> void:
	var now := int(Time.get_unix_time_from_system())
	var cfg := ConfigFile.new()
	cfg.load(_session_file)
	var last := int(cfg.get_value("update", "reloaded_at", 0))
	if OS.has_feature("web") and now - last > RELOAD_GUARD_SEC:
		cfg.set_value("update", "reloaded_at", now)
		cfg.save(_session_file)
		JavaScriptBridge.eval("window.location.reload()")
		return
	error_occurred.emit("A new version of the game is available. Reload the page to continue.")


func _on_sprite_request_completed(result: int, response_code: int, headers: PackedStringArray, body: PackedByteArray, object_name: String, size: int, req: HTTPRequest) -> void:
	req.queue_free()

	var key := _sprite_request_key(object_name, size)
	_pending_sprites.erase(key)

	if result != HTTPRequest.RESULT_SUCCESS or response_code != 200:
		_apply_sprite_backoff(key)
		push_error("Sprite load failed for %s (%dpx): result=%s, http=%s" % [object_name, size, str(result), str(response_code)])
		sprite_failed.emit(object_name, size, _sprite_retry_delay(key))
		return

	var img := Image.new()
	if img.load_png_from_buffer(body) == OK:
		_sprite_fail_count.erase(key)
		_sprite_backoff_until_msec.erase(key)
		sprite_loaded.emit(object_name, size, img)
	else:
		_apply_sprite_backoff(key)
		push_error("Sprite decode failed for %s (%dpx) — invalid PNG data" % [object_name, size])
		sprite_failed.emit(object_name, size, _sprite_retry_delay(key))


func _sprite_retry_delay(key: String) -> float:
	var until_msec: int = _sprite_backoff_until_msec.get(key, 0)
	return maxf(0.0, float(until_msec - Time.get_ticks_msec()) / 1000.0)



# ------------------------------------------------------------------
# Friendly errors (short text for the UI; details go to the console)
# ------------------------------------------------------------------

## A short message for a request that never got an HTTP answer (timeout, no connection...).
static func friendly_transport_error(result: int) -> String:
	match result:
		HTTPRequest.RESULT_TIMEOUT:
			return "The server took too long to answer. Try again."
		HTTPRequest.RESULT_CANT_CONNECT, HTTPRequest.RESULT_CANT_RESOLVE, HTTPRequest.RESULT_CONNECTION_ERROR:
			return "Couldn't reach the server. Check your connection and try again."
		HTTPRequest.RESULT_TLS_HANDSHAKE_ERROR:
			return "A secure connection to the server failed. Try again."
		HTTPRequest.RESULT_BODY_SIZE_LIMIT_EXCEEDED, HTTPRequest.RESULT_BODY_DECOMPRESS_FAILED, HTTPRequest.RESULT_NO_RESPONSE:
			return "The server's answer was incomplete. Try again."
	return "The connection to the server failed. Try again."


## A short message for an HTTP error status. Never mentions budgets or quotas.
static func friendly_http_error(code: int, what: String) -> String:
	if code == 429:
		return "%s The server is busy or has reached today's limit. Try again later." % what
	if code >= 500:
		return "%s The server had a problem (HTTP %d). Try again in a moment." % [what, code]
	if code == 404:
		return "%s The server lost this session. Reload the page if it keeps happening." % what
	if code == 401 or code == 403:
		return "%s The server refused the request (HTTP %d)." % [what, code]
	return "%s (HTTP %d) Try again." % [what, code]


func _log_failure(what: String, result: int, code: int, body_text: String) -> void:
	push_warning("[http] %s failed: result=%d http=%d body=%s" % [what, result, code, body_text.substr(0, 500)])



# ---------------------------------------------------------------- server push (WebSocket)
# Story, state, clock and status arrive as soon as they change (emitted on poll_received, the
# same path polling used). Polling is only the fallback when the socket cannot connect. The
# server sends the full state on every (re)connect, so a reconnect is also a resync.

const SOCKET_PING_SEC := 5.0
const SOCKET_FAILS_BEFORE_POLLING := 2
var _ws: WebSocketPeer = null
var _ws_session := ""
var _ws_open := false
var _ws_fails := 0
var _ws_retry_at := 0.0
var _ws_ping_at := 0.0


func socket_connected() -> bool:
	return _ws_open


## Polling is needed: no open socket and it failed to connect (again).
func socket_failed() -> bool:
	return not _ws_open and _ws_fails >= SOCKET_FAILS_BEFORE_POLLING


static func socket_url(base_url: String, sid: String) -> String:
	return base_url.replace("https://", "wss://").replace("http://", "ws://").trim_suffix("/") + "/sessions/%s/ws" % sid


func ensure_socket() -> void:
	if session_id.is_empty():
		return
	if _ws != null and _ws_session == session_id:
		return
	if Time.get_ticks_msec() / 1000.0 < _ws_retry_at:
		return
	close_socket()
	_ws = WebSocketPeer.new()
	if _ws.connect_to_url(socket_url(backend_url, session_id)) != OK:
		_ws = null
		_socket_attempt_failed()
		return
	_ws_session = session_id


func close_socket() -> void:
	if _ws != null:
		_ws.close()
	_ws = null
	_ws_open = false
	_ws_session = ""


## Asks the server for the current state now (tab focus). False when no socket is open.
func socket_resync() -> bool:
	if not _ws_open or _ws == null:
		return false
	_ws.send_text(JSON.stringify({"type": "resync"}))
	return true


func _socket_attempt_failed() -> void:
	_ws_fails += 1
	_ws_retry_at = Time.get_ticks_msec() / 1000.0 + minf(30.0, pow(2.0, _ws_fails))


func _process(_delta: float) -> void:
	if _ws == null:
		return
	_ws.poll()
	var now := Time.get_ticks_msec() / 1000.0
	match _ws.get_ready_state():
		WebSocketPeer.STATE_OPEN:
			if not _ws_open:
				_ws_open = true
				_ws.send_text(JSON.stringify({"token": game_client_token, "member_id": member_id}))
				_ws_ping_at = now + SOCKET_PING_SEC
			while _ws != null and _ws.get_available_packet_count() > 0:
				_ws_fails = 0
				var msg = JSON.parse_string(_ws.get_packet().get_string_from_utf8())
				if not (msg is Dictionary):
					continue
				var kind := str(msg.get("type", ""))
				if kind == "state" and msg.get("state") is Dictionary and _ws_session == session_id:
					DebugLog.take_from_state(msg["state"])  # ticks played by others or the timer reach the debug panel too
					poll_received.emit(msg["state"])
				elif kind == "moving":
					world_moving.emit()
				elif kind == "narration" and _ws_session == session_id:
					narration_pushed.emit(str(msg.get("text", "")))
			if _ws != null and now >= _ws_ping_at:
				_ws.send_text(JSON.stringify({"type": "ping"}))
				_ws_ping_at = now + SOCKET_PING_SEC
		WebSocketPeer.STATE_CLOSED:
			var was_open := _ws_open
			var code := _ws.get_close_code()
			_ws = null
			_ws_open = false
			_ws_session = ""
			if was_open and code < 4000:
				_ws_retry_at = now + 1.0  # dropped (e.g. a deploy): reconnect soon; the server resends the state
			else:
				_socket_attempt_failed()  # never opened, or refused: back off; polling covers meanwhile
