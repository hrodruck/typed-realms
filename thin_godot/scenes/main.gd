extends Node2D

## Main coordinator for the Thin Godot client (Phase 3 / Tier 1).
## Mirrors the legacy layout structure as closely as possible.

const CommandHistory := preload("res://scripts/command_history.gd")
const ChainTiming := preload("res://scripts/chain_timing.gd")
const Hotkeys := preload("res://scripts/hotkeys.gd")
const HotkeysMenu := preload("res://scripts/hotkeys_menu.gd")
const MP := preload("res://scripts/multiplayer_sync.gd")
const LockLevel := preload("res://scripts/lock_level.gd")
const PlayerPrefs := preload("res://scripts/player_prefs.gd")

@onready var grid_panel: GridPanel = $GridPanel
@onready var narrative_panel: NarrativePanel = $NarrativePanel
@onready var input_buffer: TextEdit = $InputBuffer
@onready var recompute_button: Button = $InputBuffer/RecomputeButton
@onready var thinking_label: Label = $LLMThinkingLabel
@onready var status_label: Label = $StatusLabel
@onready var live_countdown_label: Label = $LiveCountdown
@onready var hover_preview: TextureRect = $HoverPreview
@onready var hover_instruction: TextEdit = $HoverInstruction
@onready var arrow_hint: Label = $ArrowHint
@onready var action_rules_label: RichTextLabel = $ActionRulesLabel
@onready var cheat_mode_button: Button = $UICanvas/CheatModeButton
@onready var debug_button: Button = $UICanvas/DebugButton
@onready var level_editor_button: Button = $UICanvas/LevelEditorButton
@onready var cheat_mode_screen: Control = $UICanvas/CheatModeScreen
@onready var debug_screen: Control = $UICanvas/DebugScreen
@onready var level_editor_screen: Control = $UICanvas/LevelEditorScreen
@onready var intro_screen: Control = $UICanvas/IntroScreen
@onready var play_level_picker: Control = $UICanvas/PlayLevelPicker
# Built in code (main.tscn stays untouched): the Smart Assistant button takes the old Cheat
# Mode button's top-right slot, and its screen lives in UICanvas next to the Level Editor.
var smart_assistant_button: Button
var smart_assistant_screen: Control

var _backend  # Will be the BackendClient autoload singleton
var _game_ui_nodes: Array[Node] = []
var _current_state: Dictionary = {}
var _last_world_version := -1
var _status_pulse: Tween
var _status_pulse_token := 0
# Library level to reopen in the editor after "Play from start" (empty: the session's level).
var _editor_return_level := ""

# Hover state
var _hover_highres_cache: Dictionary = {}  # object_name -> Image (256px)
var _hover_fill_cache: Dictionary = {}  # object_name -> fill_cell version of its 256px image
var _hover_descriptions: Dictionary = {}   # object_name -> last sprite_description seen (for invalidation on death etc.)
var _last_hovered_cell := Vector2i(-1, -1)
# Clicked tile: the hover panel stays on it (so its description can be scrolled) until the
# same tile is clicked again or Esc is pressed. (-1, -1): nothing selected.
var _selected_cell := Vector2i(-1, -1)
var _selection_overlay: Control
var _input_focused_at_press := false  # command box focus just before the latest click
var _command_history := CommandHistory.new()  # Up/Down in the command box: prompts sent this session
var _original_action_rules_text: String = ""  # level PlayerInstructions, shown in the help popup
var help_button: Button
var main_menu_button: Button
# Hotkey prototype: arrows move a target tile, number keys fill the prompt with the seat's slots (server-side).
var hotkeys_button: Button
var hotkeys_menu: Control
var hotkeys = Hotkeys.new()
var _hotkey_target := Vector2i(-1, -1)  # arrow-key target tile, (-1, -1): none
var _hotkey_target_overlay: Control
# Esc in the prompt box releases its focus ("pick mode"): arrows then write a coordinate at the
# text cursor, replacing the one they inserted (flat text offset + length), and typing returns.
var _kb_pick := false
var _kb_start := 0
var _kb_len := 0
# Grid clicks insert one coordinate and later clicks replace it, until the player types.
# text_changed arrives a frame later, so the span stays while the box still matches what we wrote.
var _click_span_on := false
var _click_span_at := 0
var _click_span_len := 0
var _click_span_snapshot := ""
# After the opening tick, the prompt hint is the queued next action, or "I wait".
var _past_first_tick := false
var _buffered_enter_text := ""  # Enter pressed while a non-chain request was in flight
var help_popup: Control
var language_button: Button
var language_popup: Control
# Tick-chain mode (server TICK_CHAIN=on): after a tick with pending_actions, wait the reaction
# window (counted from when the tick is on screen). Any key pauses the chain; it stays paused
# until Enter (empty: continue now; with a command: replace it) or Esc (stop).
var _chain_token := 0  # bumped to cancel a scheduled next tick
var _chain_in_flight := false  # the turn in flight is a chain tick (keep what the player typed)
var _chain_pending_text := ""  # the chain's remaining actions while it waits to continue
var _chain_paused := false  # a key was pressed; do not auto-resume
# Live-clock realms (state.live_clock): the world does not wait. Typing never pauses the chain,
# there is no pause or Esc stop, and the next tick is requested after every window while the
# half-typed command stays in the box. A command sent in time replaces the queued "wait".
var _live_clock := false
var _primitives_mode := false
var _lockstep_mode := false
var _lockstep_phase := ""
var _world_frozen := false
var _next_call_in_s := 0.0
var _next_call_at_ms := 0  # local deadline so the countdown flows between server updates
var _countdown_refresh_ms := 0
var _predicted_step := {}
# Dormant arrow steps shown locally but not yet confirmed by their own step result.
var _pending_steps: Array[Dictionary] = []
const STEP_PREDICTION_TIMEOUT_MS := 5000
var _queued_step := {}
var _step_cooldown_until_ms: int = 0
var _held_step_dir := Vector2i.ZERO
var _queued_step_dir := Vector2i.ZERO
var _step_timer: Timer
var _queued_command := ""  # submitted while a chain tick was playing: sent right after it
var _last_sent_command := ""  # restored to the box when the server rejects it
var _narration_streamed := false  # this turn's narration was already shown as it streamed in
# Optional ?lock_level= from the page: skip the picker and stay on that realm.
var _lock_level := ""
# Optional ?level= from a persistent-world share link: skip the picker and open that realm.
var _share_level := ""
# Optional ?world= shard for an isolated copy of a persistent realm.
var _share_world := ""
var _restart_persistent_entry := ""  # after a persistent-world death, Play again starts here

func _ready() -> void:
	# Center like the legacy client. Stretch keeps the 1600x700 canvas fitted to the
	# window; re-center if the viewport size still changes (resize after load).
	_center_on_viewport()
	var vp := get_viewport()
	if vp and not vp.size_changed.is_connected(_center_on_viewport):
		vp.size_changed.connect(_center_on_viewport)

	_backend = BackendClient  # Autoload singleton (see project.godot)
	_lock_level = str(_backend.lock_level) if _backend else ""
	_share_level = str(_backend.share_level) if _backend and "share_level" in _backend else MP.level_id_from_search(_page_search())
	_share_world = str(_backend.page_world) if _backend and "page_world" in _backend else MP.world_from_search(_page_search())
	if _share_world.is_empty():
		_share_world = MP.world_from_search(_page_search())
	PlayerPrefs.bind_world(_share_world)
	_apply_url_language()
	_apply_url_resume()

	_game_ui_nodes = [
		grid_panel,
		narrative_panel,
		input_buffer,
		hover_preview,
		hover_instruction,
		arrow_hint,
		action_rules_label,
		status_label,
		recompute_button,
	]

	_setup_cheat_mode()
	_setup_debug()
	_setup_level_editor()
	_setup_smart_assistant()
	_setup_help()
	_setup_language()
	_setup_hotkeys()
	_setup_intro_screen()
	_setup_play_level_picker()

	# Wire buttons
	recompute_button.pressed.connect(_on_recompute)

	# Listen to the autoload BackendClient
	_backend.state_received.connect(_on_state_received)
	_backend.error_occurred.connect(_on_error)
	if _backend.has_signal("notice_occurred"):
		_backend.notice_occurred.connect(_on_notice)
	if _backend.has_signal("server_build_changed"):
		_backend.server_build_changed.connect(_on_server_build_changed)
	_backend.thinking_changed.connect(_on_thinking_changed)
	if _backend.has_signal("narration_streamed"):
		_backend.narration_streamed.connect(_on_narration_streamed)
	_backend.sprite_loaded.connect(_on_sprite_loaded)
	if _backend.has_signal("language_updated"):
		_backend.language_updated.connect(_on_language_updated)

	# Hover exit detection (so we restore action rules text, like legacy)
	if grid_panel:
		grid_panel.mouse_exited.connect(_on_grid_mouse_exited)
		grid_panel.gui_input.connect(_on_grid_gui_input)
	_setup_tile_selection()

	_hide_game_ui()
	if not _should_autostart_from_link():
		status_label.text = "Press Play to start."
		if play_level_picker and play_level_picker.has_method("open_picker"):
			play_level_picker.open_picker()
	_setup_resume()
	_setup_multiplayer()
	_setup_tab_visibility()
	_setup_mp_banner()

	# Show the gray instructional placeholder until the player hovers a populated cell
	if hover_instruction:
		hover_instruction.visible = true
		hover_instruction.focus_mode = Control.FOCUS_NONE
		hover_instruction.mouse_filter = Control.MOUSE_FILTER_STOP
	_place_live_countdown()
	if LockLevel.should_autostart(_lock_level, _page_join_id()):
		_start_locked_level()
	elif _should_autostart_share_level():
		_start_share_level()


func _center_on_viewport() -> void:
	position = get_viewport_rect().size / 2.0


## Saved runs: the main screen offers "Continue run" when the server still has one; quiet
## reconnect status during an in-game server restart.
func _setup_resume() -> void:
	if _backend.has_signal("reconnecting"):
		_backend.reconnecting.connect(_on_reconnecting)
	if _backend.has_signal("session_resumed"):
		_backend.session_resumed.connect(_on_session_resumed)
	if play_level_picker and _backend.has_signal("saved_session_checked"):
		_backend.saved_session_checked.connect(play_level_picker.set_continue_available)
		play_level_picker.continue_requested.connect(_on_continue_requested)
	_check_saved_run()


func _check_saved_run() -> void:
	if _backend.has_method("check_saved_session"):
		_backend.check_saved_session()


func _on_continue_requested() -> void:
	_editor_return_level = ""
	_show_game_ui()
	status_label.text = "Loading your run..."
	_backend.resume_saved_session()


func _on_session_resumed() -> void:
	_current_state = {}  # the resumed or joined run's state comes next; never compare with an older run
	_mp_reset_local()
	if play_level_picker:
		play_level_picker.hide()
	if intro_screen:
		intro_screen.hide()
	_show_game_ui()


func _on_reconnecting(active: bool) -> void:
	if active:
		status_label.text = "Reconnecting to the server..."
	else:
		_render_status_line()


func _setup_intro_screen() -> void:
	if intro_screen and intro_screen.has_signal("restart_requested"):
		if not intro_screen.restart_requested.is_connected(_on_restart_requested):
			intro_screen.restart_requested.connect(_on_restart_requested)


func _setup_play_level_picker() -> void:
	if play_level_picker and play_level_picker.has_signal("play_requested"):
		if not play_level_picker.play_requested.is_connected(_on_play_level_requested):
			play_level_picker.play_requested.connect(_on_play_level_requested)


var _start_name_dialog: ConfirmationDialog
var _start_name_edit: LineEdit
var _start_name_level := ""


func _on_play_level_requested(level_name: String) -> void:
	_editor_return_level = ""
	_ask_start_name(level_name)


## A direct start asks for a name, like the join dialog does. Blank keeps the saved or default name.
func _ask_start_name(level_name: String) -> void:
	if _start_name_dialog == null:
		_start_name_dialog = ConfirmationDialog.new()
		_start_name_dialog.title = "Your name"
		_start_name_dialog.ok_button_text = "Play"
		var box := VBoxContainer.new()
		var label := Label.new()
		label.text = "Name shown to other players (leave blank for a default):"
		box.add_child(label)
		_start_name_edit = LineEdit.new()
		_start_name_edit.max_length = 24
		_start_name_edit.custom_minimum_size = Vector2(360, 0)
		_start_name_edit.text_submitted.connect(func(_t: String) -> void:
			_start_name_dialog.hide()
			_on_start_name_confirmed())
		box.add_child(_start_name_edit)
		_start_name_dialog.add_child(box)
		_start_name_dialog.confirmed.connect(_on_start_name_confirmed)
		_start_name_dialog.canceled.connect(_on_start_name_canceled)
		add_child(_start_name_dialog)
	_start_name_level = level_name
	_start_name_edit.text = _remembered_name()
	if play_level_picker:
		play_level_picker.hide()
	_start_name_dialog.popup_centered(Vector2i(420, 160))
	_start_name_edit.grab_focus()


func _on_start_name_confirmed() -> void:
	var level_name := _start_name_level
	_start_name_level = ""
	if level_name.is_empty():
		return
	var chosen := _start_name_edit.text.strip_edges() if _start_name_edit else ""
	if chosen != "":
		_remember_name(chosen)
		_mp_my_name = chosen
	if _backend and "start_display_name" in _backend:
		_backend.start_display_name = chosen
	_start_session_at(level_name)


func _on_start_name_canceled() -> void:
	_start_name_level = ""
	if play_level_picker and play_level_picker.has_method("open_picker"):
		play_level_picker.open_picker()


func _on_play_from_start_requested(entrypoint: String, edited_level: String) -> void:
	# A new session syncs the library (latest versions) and starts at the dungeon's first room.
	_current_state = {}
	_clear_tile_selection()
	if play_level_picker:
		play_level_picker.hide()
	if intro_screen:
		intro_screen.hide()
	_start_session_at(entrypoint)
	_editor_return_level = edited_level


func _start_session_at(level_name: String) -> void:
	_mp_reset_local()
	_show_game_ui()
	status_label.text = "Connecting to Python backend..."
	if _backend and _backend.has_method("create_and_start_session"):
		_backend.create_and_start_session(level_name)


func _page_search() -> String:
	if not OS.has_feature("web"):
		return ""
	var search = JavaScriptBridge.eval("window.location.search", true)
	return "" if search == null else str(search)


## Apply ?lang= / ?language= before the HUD, picker, or a locked/share auto-start.
func _apply_url_language() -> void:
	var lang := ""
	if _backend and "page_language" in _backend:
		lang = str(_backend.page_language).strip_edges()
	if lang.is_empty():
		lang = PlayerPrefs.language_from_search(_page_search())
	if not lang.is_empty():
		PlayerPrefs.save_language(lang)


## Cache ?resume= before a locked or shared realm auto-starts. Persist only after /start succeeds.
func _apply_url_resume() -> void:
	var code := ""
	if _backend and "page_resume" in _backend:
		code = str(_backend.page_resume).strip_edges()
	if code.is_empty():
		code = PlayerPrefs.resume_from_search(_page_search())
	if not code.is_empty() and _backend and "page_resume" in _backend:
		_backend.page_resume = code


func _page_join_id() -> String:
	return MP.join_id_from_search(_page_search())


func _should_autostart_share_level() -> bool:
	return not _share_level.strip_edges().is_empty() and _page_join_id().is_empty() and not LockLevel.is_locked(_lock_level)


func _should_autostart_from_link() -> bool:
	return LockLevel.should_autostart(_lock_level, _page_join_id()) or _should_autostart_share_level()


func _start_locked_level() -> void:
	_editor_return_level = ""
	_current_state = {}
	_clear_tile_selection()
	if play_level_picker:
		play_level_picker.hide()
	if intro_screen:
		intro_screen.hide()
	_start_session_at(_lock_level)


func _start_share_level() -> void:
	_editor_return_level = ""
	_current_state = {}
	_clear_tile_selection()
	if play_level_picker:
		play_level_picker.hide()
	if intro_screen:
		intro_screen.hide()
	_start_session_at(_share_level)


## Death, victory, restart, or Main menu: locked visits stay on that realm.
func _leave_run_to_start() -> void:
	_hide_game_ui()
	if LockLevel.is_locked(_lock_level):
		_start_locked_level()
		return
	status_label.text = "Press Play to start."
	if play_level_picker and play_level_picker.has_method("open_picker"):
		play_level_picker.open_picker()
	_check_saved_run()


func _is_run_ended() -> bool:
	var ended: bool = _current_state.get("has_ended", false)
	var won: bool = _current_state.get("has_won", false)
	var lost: bool = _current_state.get("has_lost", false)
	return ended and (won or lost)


func _check_level_sanity(grid: Array, objects: Dictionary) -> void:
	"""Lightweight check after level editor apply or state update.
	If the data looks broken (common with bad custom levels), show a friendly message
	instead of letting later code hard-fail with confusing errors."""
	var looks_bad := false
	if grid.is_empty():
		looks_bad = true
	elif objects.is_empty() or not MP.has_player_body(objects):
		# A player's body (ControlledBy) is the main playable object; its absence usually means a broken edit
		looks_bad = true

	if looks_bad and status_label:
		status_label.text = "Warning: scene data may be invalid (possibly from a custom edit in the Scene Editor). The game may not behave correctly."
		# Keep the message visible for a bit; normal status updates will overwrite on next turn



## Mid-game "Main menu": the run stays saved (no leave_session), so the main screen offers
## "Continue run". Waits for a turn in progress so its answer isn't lost.
func _on_main_menu_pressed() -> void:
	if _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		status_label.text = "Please wait — request in progress..."
		return
	if help_popup:
		help_popup.visible = false
	if language_popup:
		language_popup.close()
	_editor_return_level = ""
	_current_state = {}
	_clear_tile_selection()
	if LockLevel.is_locked(_lock_level):
		if _backend.has_method("leave_session"):
			_backend.leave_session()
		_leave_run_to_start()
		return
	_hide_game_ui()
	status_label.text = "Press Play to start."
	if play_level_picker and play_level_picker.has_method("open_picker"):
		play_level_picker.open_picker()
	_check_saved_run()


func _on_restart_requested() -> void:
	if intro_screen:
		intro_screen.hide()
	_current_state = {}
	_clear_tile_selection()
	if _backend.has_method("leave_session"):
		_backend.leave_session()  # back to the main screen: the run is over
	var fresh_entry := _restart_persistent_entry.strip_edges()
	_restart_persistent_entry = ""
	if not fresh_entry.is_empty():
		# Persistent permadeath: start a new session at the world's entry room.
		# Token and resume code stay; the server has already reset the dead character.
		_start_session_at(fresh_entry)
		return
	_leave_run_to_start()


func _setup_cheat_mode() -> void:
	# Cheat Mode is no longer offered in the UI; its slot belongs to the Smart Assistant button.
	if cheat_mode_button:
		cheat_mode_button.visible = false
		cheat_mode_button.disabled = true
	if cheat_mode_screen and cheat_mode_screen.has_signal("closed"):
		if not cheat_mode_screen.closed.is_connected(_on_cheat_mode_closed):
			cheat_mode_screen.closed.connect(_on_cheat_mode_closed)


func _on_cheat_mode_closed() -> void:
	_show_game_ui()


func _setup_help() -> void:
	var canvas := get_node_or_null("UICanvas")
	if canvas == null:
		return
	help_popup = preload("res://scripts/help_popup.gd").new()
	canvas.add_child(help_popup)
	help_popup.set_instructions(_original_action_rules_text)

	help_button = Button.new()
	help_button.name = "HelpButton"
	help_button.text = "?  Help"
	help_button.tooltip_text = "How to play"
	help_button.focus_mode = Control.FOCUS_NONE  # keep keyboard focus in the command box
	help_button.add_theme_font_size_override("font_size", 26)
	help_button.add_theme_color_override("font_color", Color(0.08, 0.06, 0.02))
	help_button.add_theme_color_override("font_hover_color", Color(0, 0, 0))
	help_button.add_theme_color_override("font_pressed_color", Color(0, 0, 0))
	for state in ["normal", "hover", "pressed"]:
		var box := StyleBoxFlat.new()
		box.bg_color = {"normal": Color(1, 0.84, 0.35), "hover": Color(1, 0.92, 0.55), "pressed": Color(0.9, 0.7, 0.2)}[state]
		box.set_corner_radius_all(8)
		box.set_border_width_all(2)
		box.border_color = Color(1, 1, 1)
		help_button.add_theme_stylebox_override(state, box)
	# Directly under the hover image preview (HoverInstruction spans x 339..774, bottom y 135,
	# relative to this node). The hover-description label below it is nudged down to make room.
	help_button.offset_left = 339.0
	help_button.offset_top = 143.0
	help_button.offset_right = 509.0  # Hotkeys (517..637) and Main menu (645..774) to its right
	help_button.offset_bottom = 191.0
	if action_rules_label:
		action_rules_label.offset_top = 199.0
	help_button.visible = false
	help_button.pressed.connect(func(): help_popup.open())
	add_child(help_button)

	# Hotkeys takes the old Recompute slot between Help (339..509) and Main menu (645..774);
	# Recompute is off by default and stays hidden.
	hotkeys_button = Button.new()
	hotkeys_button.name = "HotkeysButton"
	hotkeys_button.text = "Hotkeys"
	hotkeys_button.tooltip_text = "Arrow keys and number slots for the prompt"
	hotkeys_button.focus_mode = Control.FOCUS_NONE
	hotkeys_button.add_theme_font_size_override("font_size", 22)
	hotkeys_button.offset_left = 517.0
	hotkeys_button.offset_top = help_button.offset_top
	hotkeys_button.offset_right = 637.0
	hotkeys_button.offset_bottom = help_button.offset_bottom
	hotkeys_button.visible = false
	hotkeys_button.pressed.connect(_open_hotkeys_menu)
	add_child(hotkeys_button)

	# Back to the main screen without ending the run: "Continue run" brings it back.
	main_menu_button = Button.new()
	main_menu_button.name = "MainMenuButton"
	main_menu_button.text = "Main menu"
	main_menu_button.tooltip_text = "Back to the main screen. Your run is kept: use Continue run."
	main_menu_button.focus_mode = Control.FOCUS_NONE
	main_menu_button.add_theme_font_size_override("font_size", 22)
	main_menu_button.offset_left = 645.0
	main_menu_button.offset_top = help_button.offset_top
	main_menu_button.offset_right = 774.0
	main_menu_button.offset_bottom = help_button.offset_bottom
	main_menu_button.visible = false
	main_menu_button.pressed.connect(_on_main_menu_pressed)
	add_child(main_menu_button)

	# Recompute is a rarely needed tool: it leaves the command box for this row, plain like
	# Main menu (main.tscn keeps it under InputBuffer; it is moved here at runtime).
	if recompute_button:
		recompute_button.reparent(self, false)
		recompute_button.text = "Recompute"
		recompute_button.focus_mode = Control.FOCUS_NONE
		recompute_button.custom_minimum_size = Vector2.ZERO
		recompute_button.add_theme_font_size_override("font_size", 18)
		recompute_button.offset_left = 551.0
		recompute_button.offset_top = help_button.offset_top
		recompute_button.offset_right = 639.0
		recompute_button.offset_bottom = help_button.offset_bottom


func _setup_language() -> void:
	var canvas := get_node_or_null("UICanvas")
	if canvas == null:
		return
	language_popup = preload("res://scripts/language_popup.gd").new()
	canvas.add_child(language_popup)
	language_popup.applied.connect(_on_language_applied)

	language_button = Button.new()
	language_button.name = "LanguageButton"
	language_button.tooltip_text = "Change the language of Player View, instructions, and Sprite View"
	language_button.focus_mode = Control.FOCUS_NONE
	language_button.add_theme_font_size_override("font_size", 18)
	language_button.add_theme_color_override("font_color", Color(0.08, 0.06, 0.02))
	language_button.add_theme_color_override("font_hover_color", Color(0, 0, 0))
	language_button.add_theme_color_override("font_pressed_color", Color(0, 0, 0))
	for state in ["normal", "hover", "pressed"]:
		var box := StyleBoxFlat.new()
		box.bg_color = {"normal": Color(1, 0.84, 0.35), "hover": Color(1, 0.92, 0.55), "pressed": Color(0.9, 0.7, 0.2)}[state]
		box.set_corner_radius_all(8)
		box.set_border_width_all(2)
		box.border_color = Color(1, 1, 1)
		language_button.add_theme_stylebox_override(state, box)
	language_button.anchor_left = 0.0
	language_button.anchor_right = 0.0
	language_button.offset_left = 10.0
	language_button.offset_top = 10.0
	language_button.offset_right = 250.0
	language_button.offset_bottom = 46.0
	language_button.visible = false
	language_button.pressed.connect(func():
		if language_popup:
			language_popup.open())
	canvas.add_child(language_button)
	_refresh_language_button()


func _refresh_language_button() -> void:
	if language_button == null:
		return
	var lang := str(_current_state.get("language", "")).strip_edges()
	if lang.is_empty():
		lang = PlayerPrefs.language()
	language_button.text = "Language: " + lang


func _on_language_applied(language: String) -> void:
	PlayerPrefs.save_language(language)
	_refresh_language_button()
	if _backend and _backend.has_method("save_language"):
		_backend.save_language(language)


func _on_language_updated(state: Dictionary) -> void:
	if state.has("language") and str(state.get("language", "")).strip_edges() != "":
		PlayerPrefs.save_language(str(state.get("language")))
	if _current_state.is_empty():
		_current_state = state.duplicate()
	else:
		for key in ["language", "player_instructions", "sprite_view", "narrative"]:
			if state.has(key):
				_current_state[key] = state[key]
	_refresh_language_button()
	if state.has("player_instructions"):
		_apply_player_instructions(str(state.get("player_instructions", "")))
	var narrative := str(state.get("narrative", "")).strip_edges()
	if not narrative.is_empty() and narrative_panel:
		if narrative_panel.has_method("is_pinned") and narrative_panel.is_pinned():
			pass
		elif narrative_panel.has_method("set_text_instant"):
			narrative_panel.set_text_instant(narrative)
		else:
			narrative_panel.text = narrative
	if _last_hovered_cell.x >= 0 and not _current_state.is_empty():
		_update_hover_preview()
	elif _selected_cell.x >= 0 and not _current_state.is_empty():
		_update_hover_preview()


func _setup_smart_assistant() -> void:
	var canvas := get_node_or_null("UICanvas")
	if canvas == null:
		return
	if smart_assistant_button == null:
		smart_assistant_button = Button.new()
		smart_assistant_button.name = "SmartAssistantButton"
		smart_assistant_button.text = "Smart Assistant"
		smart_assistant_button.tooltip_text = "Edit this scene with the AI assistant."
		smart_assistant_button.anchor_left = 1.0
		smart_assistant_button.anchor_right = 1.0
		smart_assistant_button.offset_left = -150.0
		smart_assistant_button.offset_top = 10.0
		smart_assistant_button.offset_right = -10.0
		smart_assistant_button.offset_bottom = 40.0
		smart_assistant_button.grow_horizontal = Control.GROW_DIRECTION_BEGIN
		smart_assistant_button.pressed.connect(_on_smart_assistant_button_pressed)
		canvas.add_child(smart_assistant_button)
	if smart_assistant_screen == null:
		var screen_script: GDScript = load("res://scripts/smart_assistant_screen.gd")
		smart_assistant_screen = screen_script.new()
		smart_assistant_screen.name = "SmartAssistantScreen"
		canvas.add_child(smart_assistant_screen)
		smart_assistant_screen.closed.connect(_on_smart_assistant_closed)
		smart_assistant_screen.level_saved.connect(_on_level_editor_saved)
		smart_assistant_screen.play_from_start_requested.connect(_on_play_from_start_requested)


func _on_smart_assistant_button_pressed() -> void:
	if smart_assistant_screen and smart_assistant_screen.has_method("open"):
		_hide_game_ui()
		smart_assistant_screen.open(_editor_return_level)


func _on_smart_assistant_closed() -> void:
	_show_game_ui()


func _setup_debug() -> void:
	if debug_button and not debug_button.pressed.is_connected(_on_debug_button_pressed):
		debug_button.pressed.connect(_on_debug_button_pressed)

	if debug_screen and debug_screen.has_signal("closed"):
		if not debug_screen.closed.is_connected(_on_debug_closed):
			debug_screen.closed.connect(_on_debug_closed)


func _on_debug_button_pressed() -> void:
	if debug_screen and debug_screen.has_method("open"):
		_hide_game_ui()
		debug_screen.open()


func _on_debug_closed() -> void:
	_show_game_ui()


func _setup_level_editor() -> void:
	if level_editor_button and not level_editor_button.pressed.is_connected(_on_level_editor_button_pressed):
		level_editor_button.pressed.connect(_on_level_editor_button_pressed)

	if level_editor_screen and level_editor_screen.has_signal("closed"):
		if not level_editor_screen.closed.is_connected(_on_level_editor_closed):
			level_editor_screen.closed.connect(_on_level_editor_closed)

	if level_editor_screen and level_editor_screen.has_signal("play_from_start_requested"):
		if not level_editor_screen.play_from_start_requested.is_connected(_on_play_from_start_requested):
			level_editor_screen.play_from_start_requested.connect(_on_play_from_start_requested)

	if level_editor_screen and level_editor_screen.has_signal("level_saved"):
		if not level_editor_screen.level_saved.is_connected(_on_level_editor_saved):
			level_editor_screen.level_saved.connect(_on_level_editor_saved)

	if level_editor_screen and level_editor_screen.has_signal("smart_assistant_requested"):
		if not level_editor_screen.smart_assistant_requested.is_connected(_on_editor_smart_assistant_requested):
			level_editor_screen.smart_assistant_requested.connect(_on_editor_smart_assistant_requested)


func _on_level_editor_button_pressed() -> void:
	if level_editor_screen and level_editor_screen.has_method("open"):
		_hide_game_ui()
		level_editor_screen.open(_editor_return_level)


func _on_level_editor_closed() -> void:
	_show_game_ui()


## Grid tab "Or just tell the assistant what you want...": hand the level as edited (unsaved
## edits included) to the Smart Assistant.
func _on_editor_smart_assistant_requested(level: Dictionary) -> void:
	if smart_assistant_screen == null or not smart_assistant_screen.has_method("open"):
		return
	level_editor_screen.close()
	_hide_game_ui()
	smart_assistant_screen.open("", level)


func _on_level_editor_saved(data: Dictionary) -> void:
	if data.get("live_result", null) is Dictionary:
		# A live edit: the room keeps running. Apply it once the editor has closed (game UI visible).
		_apply_live_edit_result.call_deferred(data["live_result"])
		return
	# Preview the edited data immediately for responsiveness.
	_apply_player_instructions(str(data.get("PlayerInstructions", "")))
	var initial_msg := str(data.get("InitialMessage", ""))
	if narrative_panel and narrative_panel.has_method("update_narrative"):
		narrative_panel.update_narrative(initial_msg)
		if narrative_panel.has_method("record_player_view"):
			narrative_panel.record_player_view(initial_msg)
	elif narrative_panel:
		narrative_panel.text = initial_msg
	var g: Array = data.get("Grid", data.get("grid", []))
	var o: Dictionary = data.get("Objects", data.get("objects", {}))
	var preview := {"grid": g, "objects": o, "sprite_urls": {}}
	_current_state = preview
	if grid_panel:
		grid_panel.update_from_state(preview)

	# The Save path now applies the level to the server (via level editor).
	# Pull the full authoritative RenderState so we have turn_number, narrative,
	# has_*, sprite_urls etc. and the edited data is the source of truth on the backend.
	if _backend and _backend.has_method("refresh_state"):
		_backend.refresh_state()

	# Light sanity check for custom levels (graceful recovery)
	_check_level_sanity(g, o)


## The room after a live scene edit: the server's state (ticks it played meanwhile first), no intro.
func _apply_live_edit_result(result: Dictionary) -> void:
	var line := "Scene updated."
	var conflicts: Array = result.get("conflicts", [])
	if not conflicts.is_empty():
		var parts := PackedStringArray()
		for c in conflicts:
			parts.append(str(c))
		line += " Conflicts: " + "; ".join(parts) + "."
	var state = result.get("state", {})
	if state is Dictionary and not (state as Dictionary).is_empty():
		_on_state_received(state)
	if status_label:
		status_label.text = line


# Recompute is off by default; only realms with "Recompute": true (state.recompute_enabled) show the button.
func _update_recompute_button() -> void:
	if recompute_button:
		recompute_button.visible = grid_panel.visible and bool(_current_state.get("recompute_enabled", false))


func _hide_game_ui() -> void:
	if not _chain_pending_text.is_empty():
		_hold_chain("stop")
	_chain_token += 1
	_chain_pending_text = ""
	_chain_paused = false
	for node in _game_ui_nodes:
		if node:
			node.visible = false
	_current_state.erase("queued_commands")
	_show_live_countdown("")
	_past_first_tick = false
	if input_buffer:
		input_buffer.placeholder_text = FIRST_TICK_PLACEHOLDER
	_stop_status_pulse()
	if cheat_mode_button:
		cheat_mode_button.visible = false
	_set_top_buttons(false)
	if help_button:
		help_button.visible = false
	if main_menu_button:
		main_menu_button.visible = false
	if hotkeys_button:
		hotkeys_button.visible = false
	if hotkeys_menu:
		hotkeys_menu.close_menu()
	_clear_hotkey_target()
	if help_popup:
		help_popup.visible = false
	if language_button:
		language_button.visible = false
	if language_popup:
		language_popup.close()


## Multiplayer settings, Debug, Scene Editor and Smart Assistant always show and hide together.
func _set_top_buttons(on: bool) -> void:
	for b in [play_together_button, debug_button, level_editor_button, smart_assistant_button]:
		if b:
			b.visible = on


func _show_game_ui() -> void:
	for node in _game_ui_nodes:
		if node:
			node.visible = true
	if cheat_mode_button:
		cheat_mode_button.visible = false
	_set_top_buttons(true)
	if help_button:
		help_button.visible = true
	if language_button:
		language_button.visible = true
		_refresh_language_button()
	if main_menu_button:
		main_menu_button.visible = not LockLevel.is_locked(_lock_level)
	if hotkeys_button:
		hotkeys_button.visible = true
	_update_recompute_button()

	var busy := false
	if _backend and _backend.has_method("is_turn_busy"):
		busy = _backend.is_turn_busy()
	_on_thinking_changed(busy)
	if not busy:
		_refresh_status_from_state()


func _submit_command() -> void:
	if _is_run_ended():
		return
	var cmd = input_buffer.text.strip_edges()
	if cmd.is_empty():
		if not _chain_pending_text.is_empty() and not _multiplayer:
			_continue_chain_now()  # empty Enter: play the next tick now
			return
		# Multiplayer: the server plays the ticks, so empty Enter sends the box's suggestion ("wait" too).
		# Empty Enter sends what the box suggests (not the opening instruction).
		cmd = MP.empty_enter_command(input_buffer.placeholder_text, FIRST_TICK_PLACEHOLDER)
	if _backend and _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		if _chain_in_flight:
			# A chain tick is playing and cannot be taken back: stop the rest of the chain and
			# send this command as soon as the tick lands. (Live clock: nothing is stopped; the
			# command simply becomes the next move.)
			_chain_token += 1
			_chain_pending_text = ""
			if not _live_clock:
				_hold_chain("stop")
			_queued_command = cmd
			_command_history.push(cmd)
			input_buffer.text = ""
			_clear_tile_selection()
			status_label.text = ("Next move: " if _live_clock else "Chain stopped. Sending after this tick: ") \
					+ ChainTiming.short_pending(cmd)
			return
		_buffered_enter_text = cmd  # latest Enter wins; sent when the request lands
		_clear_tile_selection()
		status_label.text = "Please wait — request in progress... Will send: " + ChainTiming.short_pending(cmd)
		return
	var replaced_chain := not _chain_pending_text.is_empty()
	_chain_token += 1
	_chain_pending_text = ""
	_chain_paused = false
	_command_history.push(cmd)
	_last_sent_command = cmd
	input_buffer.text = ""  # anything typed from now on is the next command
	_clear_hotkey_target()
	_clear_tile_selection()
	status_label.text = ("Chain stopped. Sending: " if replaced_chain and not _live_clock else "Sending: ") + cmd
	_backend.send_player_command(cmd)


## Stops the rest of the chain without sending anything (Esc).
func _stop_chain() -> void:
	_hold_chain("stop")
	_chain_token += 1
	_chain_pending_text = ""
	_chain_paused = false
	status_label.text = "Chain stopped."


## Up (older) / Down (newer) in the command box. Only on the top / bottom visual row (wrapped rows
## count), so a long or multi-line command can still be edited with the arrow keys, like a terminal.
## Down past the newest restores what was being typed.
func _recall_command(older: bool) -> bool:
	if not CommandHistory.caret_on_edge_row(input_buffer, older):
		return false
	var recalled = _command_history.previous(input_buffer.text) if older else _command_history.next()
	if recalled == null:
		return false
	input_buffer.text = str(recalled)
	var last_line := input_buffer.get_line_count() - 1
	input_buffer.set_caret_line(last_line)
	input_buffer.set_caret_column(input_buffer.get_line(last_line).length())
	return true


func _on_recompute() -> void:
	if _is_run_ended():
		return
	if _backend and _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		status_label.text = "Please wait — request in progress..."
		return
	status_label.text = "Recomputing..."
	_backend.recompute_last_turn()


func _on_notice(message: String) -> void:
	if status_label:
		status_label.text = message


func _on_server_build_changed(_build: String) -> void:
	# A deploy restarted the server: accept the next state even if world_version looks older.
	_last_world_version = -1
	if _current_state.has("world_version"):
		_current_state["world_version"] = -1


func _on_error(message: String) -> void:
	if _resume_switch_pending:
		_resume_switch_pending = false
		if _invite_resume_error:
			_invite_resume_error.text = message
			_invite_resume_error.visible = true
		if _invite_dialog:
			_invite_dialog.popup_centered()
		status_label.text = message
		push_error(message)
		return
	if _chain_in_flight or not _chain_pending_text.is_empty():
		_hold_chain("stop")
	_chain_token += 1
	_chain_in_flight = false
	_chain_pending_text = ""
	_chain_paused = false
	_queued_command = ""
	_buffered_enter_text = ""
	var failed_join := _join_request_pending
	_join_request_pending = false
	if failed_join:
		_mp_joining = false
	if input_buffer.text.is_empty() and not _last_sent_command.is_empty():
		input_buffer.text = _last_sent_command  # nothing was played: keep it to retry
	_stop_status_pulse()
	status_label.text = message if failed_join else ("Error: " + message)
	push_error(message)
	if play_level_picker and play_level_picker.visible and play_level_picker.has_method("set_status"):
		play_level_picker.set_status(message)
	elif (failed_join or not LockLevel.is_locked(_lock_level)) and play_level_picker and play_level_picker.has_method("open_picker"):
		_hide_game_ui()
		play_level_picker.open_picker()
		if play_level_picker.has_method("set_status"):
			play_level_picker.set_status(message)
		_check_saved_run()  # the run may still be there to continue


func _on_thinking_changed(is_thinking: bool) -> void:
	if is_thinking:
		_narration_streamed = false  # (a) "The world is moving..." on the one status line
	else:
		_stop_status_pulse()
	_render_status_line()


func _start_status_pulse(message: String) -> void:
	if thinking_label == null:
		return
	_status_pulse_token += 1
	thinking_label.text = message
	thinking_label.visible = true
	thinking_label.modulate.a = 1.0
	if _status_pulse:
		_status_pulse.kill()
	_status_pulse = create_tween()
	_status_pulse.set_loops()
	_status_pulse.tween_property(thinking_label, "modulate:a", 0.28, 0.85).set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_IN_OUT)
	_status_pulse.tween_property(thinking_label, "modulate:a", 1.0, 0.85).set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_IN_OUT)


func _stop_status_pulse() -> void:
	_status_pulse_token += 1
	if _status_pulse:
		_status_pulse.kill()
		_status_pulse = null
	if thinking_label:
		thinking_label.modulate.a = 1.0
		thinking_label.visible = false


func _pulse_loading_room() -> void:
	_start_status_pulse("Loading scene...")
	var token := _status_pulse_token
	var timer := get_tree().create_timer(1.7)
	timer.timeout.connect(func() -> void:
		if token != _status_pulse_token:
			return
		if _backend and _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
			return
		_stop_status_pulse()
		_refresh_status_from_state()
	)


func _on_sprite_loaded(object_name: String, size: int, image: Image) -> void:
	if size == 256:
		_hover_highres_cache[object_name] = image
		_hover_fill_cache.erase(object_name)
		# If we're currently hovering a cell that uses this sprite, refresh the preview
		_update_hover_preview()


## Typing in the box holds a waiting tick chain (Enter and Esc are handled on their own).
func _pause_chain_for_typing(event: InputEventKey) -> void:
	if event.keycode != KEY_ENTER and event.keycode != KEY_KP_ENTER and event.keycode != KEY_ESCAPE \
			and not event.echo and not _chain_pending_text.is_empty() and not _chain_in_flight \
			and not _live_clock:
		if not _chain_paused:
			_hold_chain("pause")
		_chain_paused = true


func _input(event: InputEvent) -> void:
	if event is InputEventKey and not event.pressed:
		var rel_delta := Hotkeys.arrow_delta(event.keycode)
		if rel_delta != Vector2i.ZERO and rel_delta == _held_step_dir:
			_held_step_dir = Vector2i.ZERO
		return
	# Existing Enter key handling for input
	if event is InputEventKey and event.pressed:
		if _handle_hotkey(event):
			get_viewport().set_input_as_handled()
			return
		_pause_chain_for_typing(event)
		if event.keycode == KEY_ENTER or event.keycode == KEY_KP_ENTER:
			if event.shift_pressed and input_buffer.has_focus():
				# Shift+Enter: a newline in the command (sent as typed).
				input_buffer.insert_text_at_caret("\n")
				get_viewport().set_input_as_handled()
				return
			if input_buffer.has_focus() or not _chain_pending_text.is_empty():
				_submit_command()
				get_viewport().set_input_as_handled()
				return
		if (event.keycode == KEY_UP or event.keycode == KEY_DOWN) and input_buffer.has_focus() \
				and not (event.shift_pressed or event.alt_pressed or event.ctrl_pressed or event.meta_pressed):
			if _recall_command(event.keycode == KEY_UP):
				get_viewport().set_input_as_handled()
				return
		if event.keycode == KEY_ESCAPE and not _chain_pending_text.is_empty() and not _live_clock:
			_stop_chain()
			get_viewport().set_input_as_handled()
			return
		if event.keycode == KEY_ESCAPE and _selected_cell.x >= 0 and grid_panel.is_visible_in_tree() \
				and not (help_popup and help_popup.visible):
			_clear_tile_selection()
			get_viewport().set_input_as_handled()
			return

	# Remember the command box focus before the GUI handles a click (a click elsewhere may
	# take it away); a grid click puts the focus back.
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		_input_focused_at_press = input_buffer.has_focus()

	# Hover detection over the grid area
	if event is InputEventMouseMotion:
		_handle_grid_hover(event.position)


func _handle_grid_hover(mouse_pos: Vector2) -> void:
	if not grid_panel or _current_state.is_empty():
		return

	if _selected_cell.x >= 0:
		return  # the panel is pinned to the selected tile

	var cell := _grid_cell_at(grid_panel.get_local_mouse_position())
	if cell.x < 0:
		if _last_hovered_cell.x >= 0:
			_set_hover_image(null)
		_last_hovered_cell = Vector2i(-1, -1)
		return

	if cell == _last_hovered_cell:
		return

	_last_hovered_cell = cell
	_update_hover_preview()


func _on_grid_mouse_exited() -> void:
	if _selected_cell.x >= 0:
		return
	_clear_hover()


## Grid size (columns, rows) of the current state, or (0, 0).
func _grid_dims() -> Vector2i:
	var grid_data: Array = _current_state.get("grid", [])
	if grid_data.is_empty() or not (grid_data[0] is Array):
		return Vector2i.ZERO
	return Vector2i((grid_data[0] as Array).size(), grid_data.size())


## On-screen rect of the grid image inside GridPanel (the texture is drawn aspect-fit, centered).
func _grid_draw_rect() -> Rect2:
	var dims := _grid_dims()
	if dims.x == 0 or dims.y == 0 or not grid_panel:
		return Rect2()
	var tex_size := Vector2(dims) * 64.0
	var panel_size := grid_panel.size
	var fit := minf(panel_size.x / tex_size.x, panel_size.y / tex_size.y)
	var shown := tex_size * fit
	return Rect2((panel_size - shown) / 2.0, shown)


## Cell (x = column, y = row) under a GridPanel-local point, or (-1, -1).
func _grid_cell_at(local: Vector2) -> Vector2i:
	var rect := _grid_draw_rect()
	if rect.size.x <= 0.0 or not rect.has_point(local):
		return Vector2i(-1, -1)
	var dims := _grid_dims()
	var rel := (local - rect.position) / rect.size
	return Vector2i(clampi(int(rel.x * dims.x), 0, dims.x - 1), clampi(int(rel.y * dims.y), 0, dims.y - 1))


func _setup_tile_selection() -> void:
	if not grid_panel:
		return
	_selection_overlay = Control.new()
	_selection_overlay.name = "TileSelectionOverlay"
	_selection_overlay.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_selection_overlay.set_anchors_preset(Control.PRESET_FULL_RECT)
	_selection_overlay.draw.connect(_draw_tile_selection)
	grid_panel.add_child(_selection_overlay)
	# Long descriptions scroll in the hover panel while a tile is pinned.
	if action_rules_label:
		action_rules_label.scroll_active = true
		action_rules_label.mouse_filter = Control.MOUSE_FILTER_STOP


func _draw_tile_selection() -> void:
	if _selected_cell.x < 0:
		return
	var rect := _grid_draw_rect()
	var dims := _grid_dims()
	if rect.size.x <= 0.0 or _selected_cell.x >= dims.x or _selected_cell.y >= dims.y:
		return
	var cell_size := rect.size / Vector2(dims)
	var r := Rect2(rect.position + Vector2(_selected_cell) * cell_size, cell_size)
	_selection_overlay.draw_rect(r.grow(-1.5), Color(1, 0.84, 0.35), false, 3.0)


## Left click on the play grid: select (pin) the tile; clicking it again unpins it. Selecting also
## types the tile's position into the command box, in the engine's own 0-based "row 0 = top,
## col 0 = left" convention. An empty box is filled with "go to Row: r, Column: c"; if the player
## has already typed, the click inserts only the bare coordinate at the caret when the box had
## focus, else after the text already there (or where a keyboard pick wrote its coordinate).
## The box takes focus either way.
func _on_grid_gui_input(event: InputEvent) -> void:
	if not (event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT):
		return
	var cell := _grid_cell_at(grid_panel.get_local_mouse_position())
	if cell.x < 0:
		return
	if cell == _selected_cell and not _one_tool_3_room():
		_clear_tile_selection()
	else:
		_select_tile(cell)
		if input_buffer.editable:
			if not _input_focused_at_press:
				_place_caret_for_click_insert()
			_insert_tile_reference(cell)
			input_buffer.grab_focus.call_deferred()
	if _input_focused_at_press:
		input_buffer.grab_focus.call_deferred()
	grid_panel.accept_event()


## The box was not focused when the tile was clicked: write after the text already there, or,
## after a keyboard pick, in place of the coordinate that pick wrote.
func _place_caret_for_click_insert() -> void:
	if _kb_pick and _kb_len > 0:
		var text := input_buffer.text
		input_buffer.text = text.substr(0, _kb_start) + text.substr(_kb_start + _kb_len)
		_kb_len = 0
		_set_caret_flat(_kb_start)
		return
	_set_caret_flat(input_buffer.text.length())


func _one_tool_3_room() -> bool:
	var level := str(_current_state.get("level_name", "")).strip_edges()
	return level == "00_prompt_warrior" or level.begins_with("prompt_warrior_")


## One Tool 3: a selected tile replaces the whole command with the go-to form.
func _overwrite_command_with_go_to(cell: Vector2i) -> void:
	var filled := Hotkeys.go_to_text(cell)
	input_buffer.text = filled
	_click_span_on = true
	_click_span_at = 0
	_click_span_len = filled.length()
	_click_span_snapshot = filled
	_kb_start = 0
	_kb_len = filled.length()
	_set_caret_flat(filled.length())


func _insert_tile_reference(cell: Vector2i) -> void:
	if _one_tool_3_room():
		_overwrite_command_with_go_to(cell)
		return
	var coord := "Row: %d, Column: %d" % [cell.y, cell.x]
	var text := input_buffer.text
	# Empty box: fill the go-to command. A later click before typing replaces the coordinate
	# and keeps the "go to " prefix.
	if text.strip_edges().is_empty() or Hotkeys.is_go_to_form(text):
		var filled := Hotkeys.go_to_text(cell)
		if text.strip_edges().is_empty() or (
				_click_span_on and text == _click_span_snapshot):
			input_buffer.text = filled
			_click_span_on = true
			_click_span_at = 0
			_click_span_len = filled.length()
			_click_span_snapshot = filled
			_set_caret_flat(filled.length())
			return
	var ref := coord
	# Another click before the player types: replace the coordinate the last click wrote.
	if _click_span_on and text == _click_span_snapshot \
			and _click_span_at >= 0 and _click_span_at + _click_span_len <= text.length():
		if _click_span_at > 0 and text.substr(_click_span_at - 1, 1).strip_edges() != "":
			ref = " " + ref
		input_buffer.text = text.substr(0, _click_span_at) + ref + text.substr(_click_span_at + _click_span_len)
		_click_span_len = ref.length()
		_click_span_snapshot = input_buffer.text
		_set_caret_flat(_click_span_at + _click_span_len)
		return
	var line := input_buffer.get_line(input_buffer.get_caret_line())
	var col := input_buffer.get_caret_column()
	if col > 0 and line.substr(col - 1, 1).strip_edges() != "":
		ref = " " + ref
	var start := _caret_flat()
	input_buffer.insert_text_at_caret(ref)
	_click_span_on = true
	_click_span_at = start
	_click_span_len = ref.length()
	_click_span_snapshot = input_buffer.text


func _select_tile(cell: Vector2i) -> void:
	_selected_cell = cell
	_last_hovered_cell = cell
	_update_hover_preview()
	if _selection_overlay:
		_selection_overlay.queue_redraw()


## Unpin the tile; the panel follows the mouse again.
func _clear_tile_selection() -> void:
	if _selected_cell.x < 0:
		return
	_selected_cell = Vector2i(-1, -1)
	if _selection_overlay:
		_selection_overlay.queue_redraw()
	_last_hovered_cell = Vector2i(-1, -1)
	if grid_panel and grid_panel.is_visible_in_tree() and not _current_state.is_empty():
		var cell := _grid_cell_at(grid_panel.get_local_mouse_position())
		if cell.x >= 0:
			_last_hovered_cell = cell
			_update_hover_preview()
			return
	_set_hover_image(null)


func _refresh_status_from_state(state: Dictionary = {}) -> void:
	if not status_label:
		return
	var data := state if not state.is_empty() else _current_state
	if data.is_empty():
		return

	var turn = data.get("turn_number", 0)
	var flags = []
	if data.get("has_won"): flags.append("VICTORY")
	if data.get("has_lost"): flags.append("DEFEAT")
	if data.get("new_level"): flags.append("→ " + str(data.get("new_level")))

	var level_name := str(data.get("level_name", ""))
	var parts: Array[String] = ["Turn %d" % turn]
	if level_name != "":
		parts.append(level_name)
	if not flags.is_empty():
		parts.append(" | ".join(flags))
	status_label.text = "  ".join(parts)


## Narration as the server writes it: shown as it grows, no typing effect (it already "types").
func _on_narration_streamed(text: String) -> void:
	if narrative_panel == null or text.is_empty():
		return
	_narration_streamed = true
	if narrative_panel.has_method("show_live_text"):
		narrative_panel.show_live_text(text)
		return
	narrative_panel.modulate = Color(1, 1, 1)
	narrative_panel.set_text_instant(text)
	if narrative_panel.has_method("show_newest"):
		narrative_panel.show_newest()


func _show_narrative(text: String, safety_note: bool) -> void:
	if narrative_panel == null:
		return
	var streamed := _narration_streamed
	_narration_streamed = false
	var pinned: bool = narrative_panel.has_method("is_pinned") and narrative_panel.is_pinned()
	if streamed and not safety_note:
		if not pinned:
			narrative_panel.modulate = Color(1, 1, 1)
			narrative_panel.set_text_instant(text)  # already read as it streamed: no retyping
		if narrative_panel.has_method("record_player_view"):
			narrative_panel.record_player_view(text)
		return
	if safety_note:
		narrative_panel.modulate = Color(1.0, 0.72, 0.72)
	else:
		narrative_panel.modulate = Color(1, 1, 1)
	if not pinned:
		if narrative_panel.has_method("update_narrative"):
			narrative_panel.update_narrative(text)
		else:
			narrative_panel.text = text
	if narrative_panel.has_method("record_player_view"):
		narrative_panel.record_player_view(text)


func _apply_player_instructions(text: String) -> void:
	if not action_rules_label:
		return
	# The corner label is now only for hover descriptions; level instructions live in the "?" popup.
	_original_action_rules_text = text
	if help_popup:
		help_popup.set_instructions(text)
	if hover_preview and hover_preview.texture == null:
		action_rules_label.text = ""


func _hold_chain(action: String) -> void:
	if _backend and _backend.has_method("hold_chain"):
		_backend.hold_chain(action)


func _on_state_received(state: Dictionary) -> void:
	hotkeys.apply_server_slots(state.get("hotkeys"))
	var resume := str(state.get("resume_code", "")).strip_edges()
	if not resume.is_empty() and status_label and not thinking_label.visible:
		status_label.tooltip_text = "Resume code: " + resume
	if _resume_switch_pending and not resume.is_empty():
		_resume_switch_pending = false
		PlayerPrefs.save_resume_code(resume)
		_sync_resume_query(resume)
		if _invite_dialog:
			_invite_dialog.hide()
		if _invite_resume_error:
			_invite_resume_error.visible = false
			_invite_resume_error.text = ""
		_current_state = {}
		_mp_last = {}
	if debug_screen and debug_screen.has_method("refresh_if_open"):
		debug_screen.refresh_if_open()
	var was_multiplayer := _multiplayer
	var notes := _mp_observe(state)
	if _multiplayer or was_multiplayer:
		if bool(state.get("queued", false)):
			# Our command waits for the other player (or the merge window): nothing to show yet.
			_show_mp_notices(notes)
			return
		if _last_world_version >= 0 and int(state.get("world_version", 0)) <= _last_world_version:
			# A step reply can carry the result without a newer world version; still settle the prediction.
			if not str(state.get("step_result", "")).is_empty() \
					and int(state.get("world_version", 0)) == _last_world_version:
				_settle_pending_steps(state, false)
				_redraw_pending_steps()
			_show_mp_notices(notes)
			return
		if not MP.should_apply(state, _current_state):
			_show_mp_notices(notes)
			return
	if not notes.is_empty():
		_show_mp_notices.call_deferred(notes)
	# Coming back to the tab: the current state is shown at once, however many ticks happened.
	_apply_state_received(state)


func _apply_state_received(state: Dictionary) -> void:
	var previous_level := str(_current_state.get("level_name", ""))
	var arrived_level := str(state.get("level_name", ""))
	var entered_room := arrived_level != "" and arrived_level != previous_level
	_current_state = state
	_last_world_version = int(state.get("world_version", _last_world_version))
	_join_request_pending = false
	if state.has("queued_commands"):
		_render_status_line()
	_live_clock = bool(state.get("live_clock", false))
	_primitives_mode = bool(state.get("primitives_mode", false))
	_lockstep_mode = bool(state.get("lockstep_mode", false))
	_lockstep_phase = str(state.get("lockstep_phase", ""))
	_world_frozen = bool(state.get("world_frozen", false))
	_next_call_in_s = float(state.get("next_call_in_s", 0.0))
	_next_call_at_ms = Time.get_ticks_msec() + int(_next_call_in_s * 1000.0)
	var predicted_before: Dictionary = _predicted_step
	var raw_q = state.get("queued_step", null)
	_queued_step = raw_q if raw_q is Dictionary else {}
	if bool(state.get("step_blocked", false)):
		_step_cooldown_until_ms = 0
	_settle_pending_steps(state, entered_room)
	var step_cd := int(state.get("step_cooldown_ms", 0))
	if step_cd > 0:
		_step_cooldown_until_ms = maxi(_step_cooldown_until_ms, Time.get_ticks_msec() + step_cd)
	if entered_room or (not _live_clock and not _primitives_mode):
		_reset_hotkey_target_for_turn()
	if input_buffer:
		input_buffer.placeholder_text = _prompt_placeholder_for(state)
	_update_recompute_button()
	_apply_player_instructions(str(state.get("player_instructions", "")))
	_refresh_language_button()

	var g: Array = state.get("grid", [])
	var o: Dictionary = state.get("objects", {})
	_check_level_sanity(g, o)

	if state.get("has_ended") and (state.get("has_won") or state.get("has_lost")):
		_clear_tile_selection()
		_restart_persistent_entry = ""
		if _is_persistent_world() and (state.get("has_lost", false) or state.get("has_won", false)):
			_restart_persistent_entry = MP.persistent_entry_level(
				str(state.get("persistent_world", "")),
				str(state.get("level_name", ""))
			)
		if intro_screen and intro_screen.has_method("show_outro"):
			intro_screen.show_outro(
				state.get("has_won", false),
				state.get("narrative", ""),
				not _restart_persistent_entry.is_empty()
			)
		_hide_game_ui()
		_refresh_status_from_state(state)
		return

	if entered_room:
		_pulse_loading_room()
		_clear_tile_selection()
	elif _selected_cell.x >= 0:
		var dims := _grid_dims()
		if _selected_cell.x >= dims.x or _selected_cell.y >= dims.y:
			_clear_tile_selection()
		elif _selection_overlay:
			_selection_overlay.queue_redraw()

	_drop_predicted_step_animation(state, g, predicted_before)
	var shown_state := _state_with_pending_steps(state)
	grid_panel.update_from_state(shown_state)
	if grid_panel.has_method("set_queued_step_hint"):
		grid_panel.set_queued_step_hint(g, _queued_step if _lockstep_phase == "scheduled" else {})

	var safety_note := str(state.get("narrative_tone", "")) == "safety"
	_show_narrative(str(state.get("narrative", "")), safety_note)
	if narrative_panel and narrative_panel.has_method("set_ambient_narrative"):
		narrative_panel.set_ambient_narrative(str(state.get("ambient_narrative", "")))

	_refresh_status_from_state(state)
	if _lockstep_mode:
		_render_status_line()

	if safety_note and not _chain_in_flight and input_buffer.text.is_empty():
		input_buffer.text = _last_sent_command  # rejected: keep it to edit
	_last_sent_command = ""
	_chain_in_flight = false
	if not _queued_command.is_empty():
		_chain_token += 1
		_chain_pending_text = ""
		_chain_paused = false
		_send_queued_command()
	else:
		_schedule_chain_tick(state)
	if _queued_command.is_empty():
		_flush_buffered_enter()

	# Pre-request high-res sprites for hover (deduped in BackendClient.fetch_sprite).
	_prefetch_highres_sprites(state)

	# If the player is still hovering a cell after the state change (e.g. killed a goblin
	# in that tile), refresh the hover image + description so sprite_description updates
	# are immediately visible.
	if _last_hovered_cell.x >= 0 and not _current_state.is_empty():
		_update_hover_preview()


func _schedule_chain_tick(state: Dictionary) -> void:
	_chain_token += 1
	_chain_paused = false
	if _multiplayer:
		_chain_pending_text = ""  # the server plays the next tick; the shared countdown shows it
		return
	var pending := str(state.get("pending_actions", ""))
	_chain_pending_text = pending
	if pending.is_empty() or _is_run_ended():
		_chain_pending_text = ""
		_show_live_countdown("")
		return
	# The window starts now: the tick (and its narration) is on screen.
	var window := ChainTiming.window_ms(int(state.get("reaction_window_ms", 0)), str(state.get("narrative", "")))
	_chain_wait(_chain_token, pending, Time.get_ticks_msec() + window)


## Waits out the reaction window, then plays the next tick. Any key pauses the chain; it stays
## paused until empty Enter (continue now), Enter with a command (replace), or Esc (stop).
## In a live-clock realm nothing pauses it: the tick is requested even while the player types.
func _chain_wait(token: int, pending: String, deadline_ms: int) -> void:
	var shown := ""
	while token == _chain_token and not _is_run_ended() and input_buffer.is_visible_in_tree():
		var now := Time.get_ticks_msec()
		var text := ""
		if _chain_paused and not _live_clock:
			text = ChainTiming.paused_text(pending)
		elif now >= deadline_ms:
			var busy: bool = _backend.has_method("is_turn_busy") and _backend.is_turn_busy()
			if not busy and not _multiplayer:  # with two players the server plays the next tick
				_show_live_countdown("")
				_continue_chain_now()
				return
			var queued := ChainTiming.live_move_queued(pending)
			text = ChainTiming.live_countdown_text(0, queued) if _live_clock else ChainTiming.countdown_text(0, pending)
		elif _live_clock:
			text = ChainTiming.live_countdown_text(deadline_ms - now, ChainTiming.live_move_queued(pending))
		else:
			text = ChainTiming.countdown_text(deadline_ms - now, pending)
		if text != shown:
			shown = text
			if _live_clock:
				_show_live_countdown(text)
			else:
				_show_live_countdown("")
				status_label.text = text
		await get_tree().create_timer(0.1).timeout
	_show_live_countdown("")


## Live-clock countdown, fully above the prompt box. 18px keeps the sentence on two lines.
func _show_live_countdown(text: String) -> void:
	if _one_tool_3_room() and text.begins_with("The world moves in "):
		# Keep the countdown itself; only the instruction after it changes.
		var dot := text.find(". ")
		if dot >= 0:
			text = text.substr(0, dot + 1) + " Press Enter to speed it up."
	_status_wanted = text
	_render_status_line()


## The one status line above the prompt: "The world is moving..." while this client's tick is in
## flight, otherwise the countdown (or the waiting line) last asked for.
var _status_wanted := ""
func _render_status_line() -> void:
	if live_countdown_label == null:
		return
	var busy: bool = _backend != null and _backend.has_method("is_turn_busy") and _backend.is_turn_busy()
	var text := MP.WORLD_MOVING_TEXT if busy and not _current_state.is_empty() else _status_wanted
	_place_live_countdown()
	var ls_line := ""
	if _lockstep_mode and not bool(_current_state.get("has_ended", false)):
		if _lockstep_phase == "dormant":
			ls_line = "Dormant (instant arrows)"
		elif _world_frozen:
			ls_line = "World paused — waiting for narrator..."
		else:
			var remaining_s: float = maxf(0.0, float(_next_call_at_ms - Time.get_ticks_msec()) / 1000.0)
			ls_line = "Next tick: %.1fs" % remaining_s
			if not _queued_step.is_empty():
				ls_line += " · Step queued"
	if not ls_line.is_empty():
		text = ls_line
	live_countdown_label.text = text
	live_countdown_label.visible = not text.is_empty()


## Pin the countdown to the gap above the prompt. The prompt top is the anchor so the
## label cannot sit on the box even if the scene offsets drift.
## Lockstep: redraw the countdown every 0.1 s so it flows smoothly (UI only).
func _process(_delta: float) -> void:
	if hover_preview != null and hover_preview.texture != null and hover_preview.is_visible_in_tree():
		if _hover_rendered_px != _hover_pixel_size():
			_update_hover_preview()
	if not _pending_steps.is_empty():
		var before := _pending_steps.size()
		_settle_pending_steps({}, false)
		if _pending_steps.size() != before:
			_redraw_pending_steps()
	if not _lockstep_mode or _lockstep_phase == "dormant" or _world_frozen:
		return
	var now_ms: int = Time.get_ticks_msec()
	if now_ms - _countdown_refresh_ms < 100:
		return
	_countdown_refresh_ms = now_ms
	_render_status_line()


func _place_live_countdown() -> void:
	if live_countdown_label == null or input_buffer == null:
		return
	var gap := 8.0
	var height := 64.0
	live_countdown_label.offset_left = input_buffer.offset_left
	live_countdown_label.offset_right = input_buffer.offset_right
	live_countdown_label.offset_bottom = input_buffer.offset_top - gap
	live_countdown_label.offset_top = live_countdown_label.offset_bottom - height
	live_countdown_label.add_theme_font_size_override("font_size", 18)
	live_countdown_label.vertical_alignment = VERTICAL_ALIGNMENT_BOTTOM
	live_countdown_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	live_countdown_label.clip_contents = true
	live_countdown_label.mouse_filter = Control.MOUSE_FILTER_IGNORE


const FIRST_TICK_PLACEHOLDER := "Type any action (e.g., look around, open door, talk, hide...)"
const LATER_TICK_PLACEHOLDER := "I wait"


## Opening tick keeps the instruction. Later ticks show the queued next action, or "I wait".
func _prompt_placeholder_for(state: Dictionary) -> String:
	var pending := str(state.get("pending_actions", "")).strip_edges()
	var chain_tick := int(state.get("chain_tick", 0))
	var turn := int(state.get("turn_number", 0))
	var live := bool(state.get("live_clock", false))
	var queued := ChainTiming.live_move_queued(pending)
	if turn <= 1 and chain_tick <= 0 and not queued:
		_past_first_tick = false
	elif queued or chain_tick > 0 or (live and turn > 1):
		_past_first_tick = true
	if not _past_first_tick:
		return FIRST_TICK_PLACEHOLDER
	var persistent := str(state.get("persistent_world", "")).strip_edges() != ""
	if _multiplayer or persistent:
		# Each player's own line of the model's Next Actions (the shared text can mention the other player).
		var mine := str(state.get("suggestion", "")).strip_edges()
		return "queued: " + mine.replace("\n", " ") if mine != "" else LATER_TICK_PLACEHOLDER
	if queued:
		return "queued: " + pending.replace("\n", " ")
	return LATER_TICK_PLACEHOLDER


## Play the next queued tick right away (empty Enter, or the window ran out).
func _continue_chain_now() -> void:
	if _chain_pending_text.is_empty() or _is_run_ended() or _multiplayer:
		return
	if _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		return
	var pending := _chain_pending_text
	_chain_token += 1
	_chain_pending_text = ""
	_chain_paused = false
	_chain_in_flight = true
	_backend.send_player_command(pending, true)


## Sends the command queued behind a chain tick once the backend is free again.
func _send_queued_command() -> void:
	var cmd := _queued_command
	_queued_command = ""
	_last_sent_command = cmd
	for _i in 40:
		if not (_backend.has_method("is_turn_busy") and _backend.is_turn_busy()):
			break
		await get_tree().create_timer(0.05).timeout
	status_label.text = "Sending: " + cmd
	_backend.send_player_command(cmd)


func _prefetch_highres_sprites(state: Dictionary) -> void:
	var high_urls: Dictionary = state.get("sprite_high_urls", {})
	var objects: Dictionary = state.get("objects", {})

	for obj_name in high_urls.keys():
		var obj = objects.get(obj_name, {})

		# Only use sprite_description (visual) to decide sprite fetches.
		# Never fall back to "state" here — that was causing Inventory (and similar)
		# to be requested ~100 times and 404 every frame.
		var sprite_desc: String = ""
		if obj is Dictionary:
			var sd = obj.get("sprite_description", "")
			if sd is String:
				sprite_desc = sd
		else:
			if "sprite_description" in obj:
				var sd = obj.sprite_description
				if sd is String:
					sprite_desc = sd

		var current_desc: String = ""
		if sprite_desc.strip_edges() != "":
			current_desc = sprite_desc

		var last_desc: String = _hover_descriptions.get(obj_name, "")
		var has_cached: bool = _hover_highres_cache.has(obj_name)

		if has_cached and current_desc == last_desc:
			continue

		if has_cached and current_desc != last_desc:
			_hover_highres_cache.erase(obj_name)
			_hover_fill_cache.erase(obj_name)

		var url: String = high_urls[obj_name]

		if url.is_empty() and current_desc != "":
			var sid: String = ""
			if _backend:
				if "session_id" in _backend:
					sid = str(_backend.session_id)
				elif _backend.has_method("get"):
					sid = str(_backend.get("session_id"))
			if sid != "":
				url = "/sessions/%s/sprites/%s/256" % [sid, obj_name]

		if not url.is_empty():
			if _backend.has_method("is_sprite_fetch_blocked") and _backend.is_sprite_fetch_blocked(obj_name, 256):
				continue
			_hover_descriptions[obj_name] = current_desc
			_backend.fetch_sprite(url, obj_name, 256)


func _update_hover_preview() -> void:
	if _last_hovered_cell.x < 0 or _current_state.is_empty():
		return

	var grid: Array = _current_state.get("grid", [])
	if grid.is_empty() or not (grid[0] is Array) or _last_hovered_cell.y >= grid.size() or _last_hovered_cell.x >= grid[0].size():
		return

	var cell: String = grid[_last_hovered_cell.y][_last_hovered_cell.x]
	var objects_in_cell := cell.split(";", false)

	var objects_dict: Dictionary = _current_state.get("objects", {})
	var z_list: Array = []

	for obj_name in objects_in_cell:
		var cell_obj_name := str(obj_name).strip_edges()
		if cell_obj_name.is_empty() or not objects_dict.has(cell_obj_name):
			continue
		var z := 100
		var obj = objects_dict[cell_obj_name]
		if obj is Dictionary:
			z = obj.get("z_index", 100)
		else:
			z = obj.z_index if "z_index" in obj else 100
		z_list.append({"name": cell_obj_name, "z": z})

	z_list.sort_custom(func(a, b): return a.z < b.z)

	# Opportunistic high-res fetch for whatever is under the cursor right now.
	# Only for objects that have a real sprite_description (prevents Inventory spam).
	for entry in z_list:
		var oname: String = entry.name
		if _hover_highres_cache.has(oname):
			continue
		var o = objects_dict.get(oname, {})
		var sprite_desc: String = ""
		if o is Dictionary:
			var sd = o.get("sprite_description", "")
			if sd is String:
				sprite_desc = sd
		else:
			if "sprite_description" in o:
				var sd = o.sprite_description
				if sd is String:
					sprite_desc = sd
		if sprite_desc.strip_edges() != "":
			if _backend.has_method("is_sprite_fetch_blocked") and _backend.is_sprite_fetch_blocked(oname, 256):
				continue
			var sid: String = ""
			if _backend:
				if "session_id" in _backend:
					sid = str(_backend.session_id)
				elif _backend.has_method("get"):
					sid = str(_backend.get("session_id"))
			if sid != "":
				var synth: String = "/sessions/%s/sprites/%s/256" % [sid, oname]
				_hover_descriptions[oname] = sprite_desc
				_backend.fetch_sprite(synth, oname, 256)

	# Update the right-side description label (mirrors legacy GridHoverHandler behavior).
	# Prefer the highest-z object that actually has a visual description
	# (so a dead goblin / item wins over the floor underneath).
	_update_hover_description(z_list, objects_dict)

	# Composite at the preview's on-screen pixel size — use a dark base like the grid renderer so
	# transparent areas (from chroma-keyed sprites) don't pick up whatever UI color is behind the preview.
	var hover_lanczos = load("res://scripts/lanczos_sprites.gd")
	var hover_px := _hover_pixel_size()
	_hover_rendered_px = hover_px
	var composite := Image.create(hover_px, hover_px, false, Image.FORMAT_RGBA8)
	composite.fill(Color(0.1, 0.1, 0.12, 1.0))

	for item in z_list:
		var img: Image = _hover_highres_cache.get(item.name)
		if img:
			# Same as the map: fill_cell objects cover the whole preview.
			img = hover_lanczos.resized(img, Vector2i(hover_px, hover_px), GridRenderer.fills_cell(objects_dict.get(item.name)))
			composite.blend_rect(img, Rect2i(0, 0, hover_px, hover_px), Vector2i.ZERO)

	if z_list.size() > 0:
		var tex := ImageTexture.create_from_image(composite)
		_set_hover_image(tex)
	else:
		_set_hover_image(null)


var _hover_rendered_px := 0

func _hover_pixel_size() -> int:
	if hover_preview == null or not hover_preview.is_inside_tree():
		return 256
	var box: Vector2 = hover_preview.size * load("res://scripts/lanczos_sprites.gd").pixel_scale(hover_preview)
	if box.x <= 0.0 or box.y <= 0.0:
		return 256
	return clampi(roundi(minf(box.x, box.y)), 1, 4096)


func _set_hover_image(tex: Texture2D) -> void:
	hover_preview.texture = tex
	# Hide the gray instructional box whenever a real hover image is shown.
	# This completely prevents any visual mixing between the gray panel and the pristine sprites.
	if hover_instruction:
		hover_instruction.visible = (tex == null)

	# When we clear the hover image (no objects or mouse left the interesting area),
	# clear the lower-right hover label (level instructions are in the "?" help popup).
	if tex == null and action_rules_label:
		action_rules_label.text = ""


func _update_hover_description(z_list: Array, objects_dict: Dictionary) -> void:
	"""Show name + sprite_description (or state) for the primary hovered object.
	Exactly parallels the legacy description_label behavior.

	We no longer blindly take the absolute highest-z (which can be Floor or
	other terrain). Instead we prefer the highest-z object in the cell that
	has a non-empty sprite_description (or state). This makes dead goblins,
	corpses, chests, etc. show their own description instead of the floor."""
	if not action_rules_label or z_list.is_empty():
		return

	# Walk from highest z (end of ascending-sorted list) and pick the first
	# one that carries a real visual/gameplay description.
	var chosen_name: String = ""
	var chosen_obj: Variant = null

	for i in range(z_list.size() - 1, -1, -1):
		var entry = z_list[i]
		var candidate_name: String = entry.name
		var candidate = objects_dict.get(candidate_name, {})
		var has_desc := false

		if candidate is Dictionary:
			var sd = candidate.get("sprite_description", "")
			var st = candidate.get("state", "")
			if (sd is String and sd.strip_edges() != "") or (st is String and st.strip_edges() != ""):
				has_desc = true
		else:
			if "sprite_description" in candidate:
				var sd = candidate.sprite_description
				if sd is String and sd.strip_edges() != "":
					has_desc = true
			elif "state" in candidate:
				var st = candidate.state
				if st is String and st.strip_edges() != "":
					has_desc = true

		if has_desc:
			chosen_name = candidate_name
			chosen_obj = candidate
			break

	# Fallback: just use the absolute highest-z thing in the cell
	if chosen_name == "":
		var top_entry = z_list[z_list.size() - 1]
		chosen_name = top_entry.name
		chosen_obj = objects_dict.get(chosen_name, {})

	var hover_name: String = chosen_name
	var obj = chosen_obj if chosen_obj != null else {}
	var sprite_view: Dictionary = _current_state.get("sprite_view", {})
	if sprite_view is Dictionary and sprite_view.has(hover_name) and sprite_view[hover_name] is Dictionary:
		var shown: Dictionary = sprite_view[hover_name]
		var view_label := str(shown.get("label", "")).strip_edges()
		var view_desc := str(shown.get("description", "")).strip_edges()
		if not view_label.is_empty():
			hover_name = view_label
		if not view_desc.is_empty():
			var safe_view_name := hover_name.replace("[", "[lb]").replace("]", "[rb]")
			var safe_view_desc := view_desc.replace("[", "[lb]").replace("]", "[rb]")
			action_rules_label.text = "[b]" + safe_view_name + "[/b]\n" + safe_view_desc
			return

	# Safe extraction — the backend can occasionally send non-string or missing
	# values for "state"/"sprite_description" (LLM variability, edge objects, etc.).
	# We must never assign bool/null/etc. to a String variable.
	var desc: String = ""
	if obj is Dictionary:
		var sd = obj.get("sprite_description", "")
		if sd is String and sd != "":
			desc = sd
		else:
			var st = obj.get("state", "")
			if st is String:
				desc = st
	else:
		if "sprite_description" in obj:
			var sd = obj.sprite_description
			if sd is String and sd != "":
				desc = sd
		elif "state" in obj:
			var st = obj.state
			if st is String:
				desc = st

	# Escape BBCode metacharacters in untrusted level data (name + description)
	# to prevent injection into the RichTextLabel.
	var safe_name := hover_name.replace("[", "[lb]").replace("]", "[rb]")
	var safe_desc := desc.replace("[", "[lb]").replace("]", "[rb]") if desc else ""

	var text := "[b]" + safe_name + "[/b]"
	if safe_desc != "":
		text += "\n" + safe_desc

	action_rules_label.text = text


func _clear_hover() -> void:
	_last_hovered_cell = Vector2i(-1, -1)
	_set_hover_image(null)
	# _set_hover_image already restores the action rules text


# --- Hotkey prototype -------------------------------------------------------------------

func _setup_hotkeys() -> void:
	if _backend and _backend.has_signal("hotkeys_saved"):
		_backend.hotkeys_saved.connect(func(values: Array) -> void: hotkeys.apply_server_slots(values))
	# Target highlight: a second outline on the grid, distinct from the clicked-tile selection.
	if grid_panel:
		_hotkey_target_overlay = Control.new()
		_hotkey_target_overlay.name = "HotkeyTargetOverlay"
		_hotkey_target_overlay.mouse_filter = Control.MOUSE_FILTER_IGNORE
		_hotkey_target_overlay.set_anchors_preset(Control.PRESET_FULL_RECT)
		_hotkey_target_overlay.draw.connect(_draw_hotkey_target)
		grid_panel.add_child(_hotkey_target_overlay)
	input_buffer.text_changed.connect(_on_prompt_text_changed_hotkeys)
	input_buffer.focus_entered.connect(_on_prompt_focus_entered_hotkeys)

	var canvas := get_node_or_null("UICanvas")
	if canvas:
		hotkeys_menu = HotkeysMenu.new()
		hotkeys_menu.setup(hotkeys)
		hotkeys_menu.save_requested.connect(func(values: Array) -> void:
			if _backend and _backend.has_method("save_hotkeys"):
				_backend.save_hotkeys(values))
		hotkeys_menu.reset_requested.connect(func() -> void:
			if _backend and _backend.has_method("save_hotkeys"):
				_backend.save_hotkeys([], true))
		canvas.add_child(hotkeys_menu)


func _open_hotkeys_menu() -> void:
	if hotkeys_menu:
		hotkeys_menu.open()


func _draw_hotkey_target() -> void:
	if _hotkey_target.x < 0:
		return
	var rect := _grid_draw_rect()
	var dims := _grid_dims()
	if rect.size.x <= 0.0 or _hotkey_target.x >= dims.x or _hotkey_target.y >= dims.y:
		return
	var cell_size := rect.size / Vector2(dims)
	var r := Rect2(rect.position + Vector2(_hotkey_target) * cell_size, cell_size)
	_hotkey_target_overlay.draw_rect(r.grow(-4.0), Color(0.35, 0.85, 1.0), false, 3.0)


func _set_hotkey_target(cell: Vector2i) -> void:
	_hotkey_target = cell
	if _hotkey_target_overlay:
		_hotkey_target_overlay.queue_redraw()


func _clear_hotkey_target() -> void:
	_set_hotkey_target(Vector2i(-1, -1))


## A new turn arrived: drop the cyan target and, if the bar still shows its coordinate, the
## coordinate too, so the next arrow press starts again from the player's neighbor.
func _reset_hotkey_target_for_turn() -> void:
	if _hotkey_target.x < 0 or _kb_pick:
		return  # while picking, the target and its coordinate stay until the player moves on
	if Hotkeys.bar_shows_target(input_buffer.text, _hotkey_target):
		input_buffer.text = ""
	_clear_hotkey_target()


## The target stays only while the bar still shows its coordinate.
func _on_prompt_text_changed_hotkeys() -> void:
	# Our own insert leaves the snapshot equal to the box. Any other edit is the player typing.
	if _click_span_on and input_buffer.text != _click_span_snapshot:
		_click_span_on = false
	if _hotkey_target.x < 0 or _kb_pick:
		return
	if not Hotkeys.bar_shows_target(input_buffer.text, _hotkey_target):
		_clear_hotkey_target()


func _hotkeys_menu_open() -> bool:
	return hotkeys_menu != null and hotkeys_menu.visible


## Another text field (editor, assistant, a menu field) has focus and holds text.
func _other_text_field_has_content() -> bool:
	var focus := get_viewport().gui_get_focus_owner()
	if focus == null or focus == input_buffer or focus == hover_instruction:
		return false
	if focus is LineEdit or focus is TextEdit:
		return not str(focus.text).is_empty()
	return false


func _hotkeys_blocked() -> bool:
	if not input_buffer.is_visible_in_tree() or _is_run_ended():
		return true
	if _hotkeys_menu_open():
		return true
	if help_popup and help_popup.visible:
		return true
	if language_popup and language_popup.visible:
		return true
	return _other_text_field_has_content()


## The box got focus back (a click, or a key below): the picked coordinate is now plain text.
func _on_prompt_focus_entered_hotkeys() -> void:
	if _kb_pick:
		_end_kb_pick()
		_clear_hotkey_target()


func _end_kb_pick() -> void:
	_kb_pick = false
	_kb_len = 0


func _caret_flat() -> int:
	var off := 0
	for i in input_buffer.get_caret_line():
		off += input_buffer.get_line(i).length() + 1
	return off + input_buffer.get_caret_column()


func _set_caret_flat(off: int) -> void:
	var parts := input_buffer.text.substr(0, off).split("\n")
	input_buffer.set_caret_line(parts.size() - 1)
	input_buffer.set_caret_column(parts[parts.size() - 1].length())


## Esc in the focused box: let go of it (the text stays) and start picking with the arrows.
func _begin_kb_pick() -> void:
	_kb_pick = true
	_kb_start = _caret_flat()
	_kb_len = 0
	input_buffer.release_focus()


## Write the target's coordinate at the cursor, replacing the one inserted before.
func _write_kb_coordinate(target: Vector2i) -> void:
	if _one_tool_3_room():
		_overwrite_command_with_go_to(target)
		_set_hotkey_target(target)
		return
	var text := input_buffer.text
	var ref := Hotkeys.coordinate_text(target)
	if _kb_start > 0 and text.substr(_kb_start - 1, 1).strip_edges() != "":
		ref = " " + ref
	input_buffer.text = text.substr(0, _kb_start) + ref + text.substr(_kb_start + _kb_len)
	_kb_len = ref.length()
	_set_caret_flat(_kb_start + _kb_len)
	_set_hotkey_target(target)


## Keys while picking (the box is released). Returns true when the key was used.
func _handle_pick_key(event: InputEventKey) -> bool:
	var k := event.keycode
	var plain := not (event.shift_pressed or event.alt_pressed or event.ctrl_pressed or event.meta_pressed)
	var delta := Hotkeys.arrow_delta(k)
	if delta != Vector2i.ZERO and plain:
		var current := _hotkey_target
		var target := Hotkeys.next_target(current, Hotkeys.find_player(_current_state.get("grid", []), _my_body_key()), delta, _grid_dims())
		if target.x >= 0:
			_write_kb_coordinate(target)
		return true
	if k == KEY_ESCAPE:
		if _kb_len == 0 and _hotkey_target.x < 0:
			return false  # nothing picked: Esc goes on to its other uses
		if _kb_len > 0:
			var text := input_buffer.text
			input_buffer.text = text.substr(0, _kb_start) + text.substr(_kb_start + _kb_len)
			_set_caret_flat(_kb_start)
			_kb_len = 0
		_clear_hotkey_target()
		return true
	if k == KEY_ENTER or k == KEY_KP_ENTER:
		input_buffer.grab_focus()  # back to the box without sending
		return true
	var typed := not (event.alt_pressed or event.ctrl_pressed or event.meta_pressed) \
			and ((event.unicode >= 32 and event.unicode != 127) or k == KEY_BACKSPACE)
	if typed and input_buffer.editable:
		_pause_chain_for_typing(event)
		_set_caret_flat(_kb_start + _kb_len)
		input_buffer.grab_focus()  # ends picking, the picked coordinate stays as text
		if k == KEY_BACKSPACE:
			input_buffer.backspace()
		else:
			input_buffer.insert_text_at_caret(String.chr(event.unicode))
		return true
	return false


## Returns true when the key was used as a hotkey.
func _handle_hotkey(event: InputEventKey) -> bool:
	if event.echo or not event.pressed:
		return false
	if _kb_pick and not input_buffer.has_focus():
		if _hotkeys_blocked():
			_end_kb_pick()
		else:
			var plain := not (event.ctrl_pressed or event.alt_pressed or event.meta_pressed or event.shift_pressed)
			var digit_slot_ok := plain and Hotkeys.digit_slot(event.keycode) > 0 \
					and hotkeys.numbers_allowed(input_buffer.text)
			if not digit_slot_ok and _handle_pick_key(event):
				return true
	elif event.keycode == KEY_ESCAPE and input_buffer.has_focus() and not _hotkeys_blocked() \
			and input_buffer.editable and not event.ctrl_pressed and not event.alt_pressed \
			and not event.meta_pressed and not event.shift_pressed \
			and (_chain_pending_text.is_empty() or _live_clock) \
			and not (_hotkey_target.x >= 0 and Hotkeys.bar_shows_target(input_buffer.text, _hotkey_target)):
		_begin_kb_pick()
		return true
	if event.ctrl_pressed or event.alt_pressed or event.meta_pressed:
		return false
	if _hotkeys_menu_open() and event.keycode == KEY_ESCAPE and not event.shift_pressed:
		hotkeys_menu.close_menu()
		return true
	if _hotkeys_blocked():
		return false
	var bar := input_buffer.text
	var delta := Hotkeys.arrow_delta(event.keycode)
	if delta != Vector2i.ZERO:
		if _one_tool_3_room() and not event.shift_pressed:
			# Prompt Warrior: an arrow moves the picked tile and replaces the whole box with its go-to command.
			var pw_current := _hotkey_target
			if pw_current.x >= 0 and not Hotkeys.bar_shows_target(bar, pw_current):
				pw_current = Vector2i(-1, -1)
			if pw_current.x < 0:
				pw_current = Hotkeys.parse_target(bar)
			var pw_target := Hotkeys.next_target(pw_current, Hotkeys.find_player(_current_state.get("grid", []), _my_body_key()), delta, _grid_dims())
			if pw_target.x < 0:
				return false
			_overwrite_command_with_go_to(pw_target)
			_set_hotkey_target(pw_target)
			_select_tile(pw_target)
			input_buffer.grab_focus()
			return true
		if not Hotkeys.arrows_allowed(bar):
			return false
		if _primitives_mode and not event.shift_pressed:
			_trigger_instant_step(delta)
			return true
		# Shift+arrows (or plain arrows outside primitives mode) move the target tile.
		var current := _hotkey_target
		if current.x >= 0 and not Hotkeys.bar_shows_target(bar, current):
			current = Vector2i(-1, -1)
		if current.x < 0:
			current = Hotkeys.parse_target(bar)
		var target := Hotkeys.next_target(current, Hotkeys.find_player(_current_state.get("grid", []), _my_body_key()), delta, _grid_dims())
		if target.x < 0:
			return false
		var keep_go_to := Hotkeys.is_go_to_form(bar)
		input_buffer.text = Hotkeys.go_to_text(target) if keep_go_to else Hotkeys.coordinate_text(target)
		input_buffer.set_caret_line(0)
		input_buffer.set_caret_column(input_buffer.get_line(0).length())
		_set_hotkey_target(target)
		input_buffer.grab_focus()
		return true
	if event.shift_pressed:
		return false
	var slot := Hotkeys.digit_slot(event.keycode)
	if slot > 0:
		var text: String = hotkeys.slot_text(slot).strip_edges()
		if text.is_empty() or not hotkeys.numbers_allowed(bar):
			return false
		input_buffer.text = text
		input_buffer.set_caret_line(input_buffer.get_line_count() - 1)
		input_buffer.set_caret_column(input_buffer.get_line(input_buffer.get_line_count() - 1).length())
		_clear_hotkey_target()
		input_buffer.grab_focus()
		return true
	if event.keycode == KEY_ESCAPE and _hotkey_target.x >= 0:
		if Hotkeys.bar_shows_target(bar, _hotkey_target):
			input_buffer.text = ""
		_clear_hotkey_target()
		return true
	return false


func _ensure_step_timer() -> void:
	if _step_timer != null:
		return
	_step_timer = Timer.new()
	_step_timer.one_shot = true
	_step_timer.timeout.connect(_on_step_timer_timeout)
	add_child(_step_timer)


func _player_step_ms(delta: Vector2i) -> int:
	var objs: Dictionary = _current_state.get("objects", {})
	var body: Variant = objs.get(_my_body_key(), {})
	var sp := 1.4
	if body is Dictionary and body.has("Speed"):
		var raw_sp := float(body.get("Speed", 1.4))
		if raw_sp > 0.0:
			sp = raw_sp
	if delta.x != 0 and delta.y != 0:
		sp *= 2.0
	return int(round(sp * 1000.0))


func _trigger_instant_step(delta: Vector2i) -> void:
	_held_step_dir = delta
	var now_ms := Time.get_ticks_msec()
	if now_ms < _step_cooldown_until_ms:
		_queued_step_dir = delta
		_ensure_step_timer()
		if _step_timer.is_stopped():
			_step_timer.start(maxf(0.05, float(_step_cooldown_until_ms - now_ms) / 1000.0))
		return
	_send_instant_step(delta)


func _send_instant_step(delta: Vector2i) -> void:
	if not _primitives_mode or _is_run_ended():
		return
	var step_ms := _player_step_ms(delta)
	_step_cooldown_until_ms = Time.get_ticks_msec() + step_ms
	_queued_step_dir = Vector2i.ZERO
	if not (_lockstep_mode and _lockstep_phase == "scheduled"):
		_predict_instant_step(delta)
	if _backend and _backend.has_method("send_player_step"):
		_backend.send_player_step([delta.y, delta.x])
	_ensure_step_timer()
	_step_timer.start(maxf(0.05, float(step_ms) / 1000.0))


## A predicted step already animated locally. When the authoritative state confirms the actor
## at the predicted tile, drop that actor's copy of the same move so it does not animate twice.
func _drop_predicted_step_animation(state: Dictionary, grid: Array, predicted: Dictionary) -> void:
	if predicted.is_empty():
		return
	var actor := str(predicted.get("actor", ""))
	var to_rc: Vector2i = predicted.get("to", Vector2i(-1, -1))
	var anims = state.get("step_animations", [])
	if actor.is_empty() or not (anims is Array) or (anims as Array).is_empty():
		return
	if not _grid_has_actor_at(grid, actor, to_rc):
		return
	var kept: Array = []
	for item in anims:
		if item is Dictionary:
			var d: Dictionary = item
			var dst = d.get("to", [])
			if str(d.get("actor", "")) == actor and dst is Array and (dst as Array).size() >= 2 \
					and int(dst[0]) == to_rc.x and int(dst[1]) == to_rc.y:
				continue
		kept.append(item)
	state["step_animations"] = kept


func _grid_has_actor_at(grid: Array, actor: String, rc: Vector2i) -> bool:
	if rc.x < 0 or rc.x >= grid.size():
		return false
	var row = grid[rc.x]
	if not (row is Array) or rc.y < 0 or rc.y >= (row as Array).size():
		return false
	var cell := str(row[rc.y])
	return actor in cell.split(";")


func _predict_instant_step(delta: Vector2i) -> void:
	var body_key := _my_body_key()
	var grid = _current_state.get("grid", [])
	if body_key.is_empty() or not (grid is Array) or grid.is_empty():
		return
	var grid_rows: Array = grid
	var rows: int = grid_rows.size()
	var first_row: Array = grid_rows[0] if grid_rows[0] is Array else []
	var cols: int = first_row.size()
	var src := Vector2i(-1, -1)
	for r in range(rows):
		var row = grid[r]
		if not (row is Array):
			continue
		for c in range(cols):
			if body_key in str(row[c]).split(";"):
				src = Vector2i(r, c)
				break
		if src.x >= 0:
			break
	if src.x < 0:
		return
	if not _pending_steps.is_empty():
		src = _pending_steps[-1].get("to", src)
	var dst := Vector2i(src.x + delta.y, src.y + delta.x)
	if dst.x < 0 or dst.x >= rows or dst.y < 0 or dst.y >= cols:
		return
	# Build predicted grid copy from the displayed position; it stays until this step's result arrives.
	var pred_grid: Array = _grid_with_body_at(grid, body_key, src)
	var src_toks := PackedStringArray()
	for t in str(pred_grid[src.x][src.y]).split(";"):
		if t != body_key and not t.is_empty():
			src_toks.append(t)
	pred_grid[src.x][src.y] = ";".join(src_toks)
	var dst_toks := PackedStringArray()
	var has_body := false
	for t in str(pred_grid[dst.x][dst.y]).split(";"):
		if not t.is_empty():
			dst_toks.append(t)
			if t == body_key:
				has_body = true
	if not has_body:
		dst_toks.append(body_key)
	pred_grid[dst.x][dst.y] = ";".join(dst_toks)
	_predicted_step = {"actor": body_key, "from": src, "to": dst}
	_pending_steps.append({"actor": body_key, "from": src, "to": dst, "seq": 0,
		"sent_ms": Time.get_ticks_msec()})
	var pred_state := _current_state.duplicate()
	pred_state["grid"] = pred_grid
	if grid_panel and grid_panel.has_method("predict_step"):
		grid_panel.predict_step(pred_state, body_key, src, dst)



## Move body_key to rc on a copy of grid (removing it from wherever it is drawn).
func _grid_with_body_at(grid: Array, body_key: String, rc: Vector2i) -> Array:
	var out: Array = []
	for r in range(grid.size()):
		var row = grid[r]
		if not (row is Array):
			out.append(row)
			continue
		var new_row: Array = []
		for c in range((row as Array).size()):
			var toks := PackedStringArray()
			for t in str(row[c]).split(";"):
				if not t.is_empty() and t != body_key:
					toks.append(t)
			new_row.append(";".join(toks))
		out.append(new_row)
	if rc.x >= 0 and rc.x < out.size() and out[rc.x] is Array and rc.y >= 0 and rc.y < (out[rc.x] as Array).size():
		var cell := str(out[rc.x][rc.y])
		out[rc.x][rc.y] = body_key if cell.is_empty() else cell + ";" + body_key
	return out


## Settle local step predictions against the server's explicit step result.
## Applied or rejected results retire the matching prediction; rejection also drops later
## predictions planned from it. Predictions expire after a timeout, and a room change clears them.
func _settle_pending_steps(state: Dictionary, entered_room: bool) -> void:
	if entered_room:
		_pending_steps.clear()
	var result := str(state.get("step_result", ""))
	var seq := int(state.get("step_seq", 0))
	if not _pending_steps.is_empty() and seq > 0 and result in ["applied", "rejected"]:
		var idx := -1
		for i in range(_pending_steps.size()):
			if int(_pending_steps[i].get("seq", 0)) == seq:
				idx = i
				break
		if idx == -1:
			for i in range(_pending_steps.size()):
				if int(_pending_steps[i].get("seq", 0)) == 0:
					idx = i
					break
		if idx != -1:
			if result == "rejected":
				_pending_steps = _pending_steps.slice(0, idx)
			else:
				_pending_steps.remove_at(idx)
	elif not _pending_steps.is_empty() and seq > 0 and result == "buffered":
		for i in range(_pending_steps.size()):
			if int(_pending_steps[i].get("seq", 0)) == 0:
				_pending_steps[i]["seq"] = seq
				break
	elif not _pending_steps.is_empty() and result.is_empty() and bool(state.get("step_blocked", false)):
		_pending_steps.clear()
	var now_ms := Time.get_ticks_msec()
	while not _pending_steps.is_empty() \
			and now_ms - int(_pending_steps[0].get("sent_ms", now_ms)) > STEP_PREDICTION_TIMEOUT_MS:
		_pending_steps.pop_front()
	_predicted_step = _pending_steps[-1] if not _pending_steps.is_empty() else {}


## The state as displayed: authoritative grid with the player drawn at the last pending prediction.
func _state_with_pending_steps(state: Dictionary) -> Dictionary:
	if _pending_steps.is_empty():
		return state
	var grid = state.get("grid", [])
	if not (grid is Array) or grid.is_empty():
		return state
	var last: Dictionary = _pending_steps[-1]
	var shown := state.duplicate()
	shown["grid"] = _grid_with_body_at(grid, str(last.get("actor", "")), last.get("to", Vector2i(-1, -1)))
	shown["step_animations"] = []
	return shown


func _redraw_pending_steps() -> void:
	if grid_panel == null or _current_state.is_empty():
		return
	grid_panel.update_from_state(_state_with_pending_steps(_current_state))



func _on_step_timer_timeout() -> void:
	if not _primitives_mode or _is_run_ended():
		_held_step_dir = Vector2i.ZERO
		_queued_step_dir = Vector2i.ZERO
		return
	var next_dir := _queued_step_dir if _queued_step_dir != Vector2i.ZERO else _held_step_dir
	if next_dir != Vector2i.ZERO:
		_send_instant_step(next_dir)


## Enter pressed while a request was in flight (not a chain tick): send it once input is free.
func _flush_buffered_enter() -> void:
	if _buffered_enter_text.is_empty():
		return
	if _backend and _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		return
	var text := _buffered_enter_text
	_buffered_enter_text = ""
	if input_buffer.text.strip_edges() != text:
		return  # the player changed the prompt meanwhile: keep what they typed
	_submit_command()


# ----------------------------------------------------------------------------
# Multiplayer settings: invite or realm share link, join dialog, polling and notices (see multiplayer_sync.gd).
# With two players the server owns the clock; this client never sends continue_chain.
# ----------------------------------------------------------------------------

const MP_POLL_SEC := 1.5
const DESKTOP_PAGE_URL := "https://rodmel.me/godot-dev/"

var _multiplayer := false
var _mp_invited := false  # the host opened the invite: poll to notice the guest
var _mp_last: Dictionary = {}
var _mp_my_name := ""
var _mp_seen_edit_version := 0
var _mp_poll_timer: Timer
var _mp_countdown_timer: Timer
var _mp_deadline_ms := 0  # the server's tick deadline (server clock, epoch ms), 0 when none
var _mp_clock_offset := 0  # server clock minus this client's wall clock, ms
var _mp_clock_offset_set := false
var _mp_focus_cb = null
var _mp_joining := false
var _join_request_pending := false
var _mp_countdown_shown := false
var play_together_button: Button
var _invite_dialog: AcceptDialog
var _invite_box: VBoxContainer
var _invite_intro_label: Label
var _invite_link_row: HBoxContainer
var _invite_link_edit: LineEdit
var _invite_link_label: Label
var _invite_copy_button: Button
var _invite_share_button: Button
var _invite_name_edit: LineEdit
var _invite_members_label: Label
var _invite_resume_hint: Label
var _invite_resume_row: HBoxContainer
var _invite_resume_label: Label
var _invite_resume_copy: Button
var _invite_resume_switch_hint: Label
var _invite_resume_switch_row: HBoxContainer
var _invite_resume_edit: LineEdit
var _invite_resume_apply: Button
var _invite_resume_error: Label
var _resume_switch_pending := false
var _join_dialog: ConfirmationDialog
var _join_name_edit: LineEdit
var _join_session_id := ""


func _setup_multiplayer() -> void:
	var canvas := get_node_or_null("UICanvas")
	if canvas == null:
		return
	play_together_button = Button.new()
	play_together_button.name = "PlayTogetherButton"
	play_together_button.text = "Multiplayer settings"
	play_together_button.tooltip_text = "Share this realm, set your name, and see who is here"
	play_together_button.focus_mode = Control.FOCUS_NONE
	play_together_button.clip_text = false
	play_together_button.anchor_left = 1.0
	play_together_button.anchor_right = 1.0
	# Wider than the old Play together slot so the longer label is not clipped; Debug stays at -450.
	play_together_button.offset_left = -670.0
	play_together_button.offset_right = -460.0
	play_together_button.offset_top = 10.0
	play_together_button.offset_bottom = 50.0
	if debug_button:
		play_together_button.offset_top = debug_button.offset_top
		play_together_button.offset_bottom = debug_button.offset_bottom
	play_together_button.visible = false
	play_together_button.pressed.connect(_open_invite_dialog)
	canvas.add_child(play_together_button)

	_invite_dialog = AcceptDialog.new()
	_invite_dialog.title = "Multiplayer settings"
	_invite_dialog.ok_button_text = "Close"
	var margin := MarginContainer.new()
	for side in ["left", "right", "top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 10)
	_invite_box = VBoxContainer.new()
	_invite_box.custom_minimum_size = Vector2(minf(560.0, get_viewport_rect().size.x - 80.0), 0)
	_invite_box.add_theme_constant_override("separation", 8)
	var invite_heading := Label.new()
	invite_heading.text = "Invite friends"
	invite_heading.add_theme_font_size_override("font_size", 20)
	_invite_box.add_child(invite_heading)
	_invite_intro_label = Label.new()
	_invite_intro_label.text = "Send this link to a friend so they can join this scene."
	_invite_intro_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_intro_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_box.add_child(_invite_intro_label)
	_invite_link_row = HBoxContainer.new()
	_invite_link_row.add_theme_constant_override("separation", 10)
	_invite_link_edit = LineEdit.new()  # kept for the copy button; the wrapped label shows the link
	_invite_link_label = Label.new()
	_invite_link_label.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	_invite_link_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_link_label.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	_invite_link_row.add_child(_invite_link_label)
	_invite_copy_button = Button.new()
	_invite_copy_button.text = "Copy link"
	_invite_copy_button.pressed.connect(_copy_invite_link)
	_invite_link_row.add_child(_invite_copy_button)
	_invite_box.add_child(_invite_link_row)
	_invite_share_button = Button.new()
	_invite_share_button.text = "Enable sharing"
	_invite_share_button.visible = false
	_invite_share_button.pressed.connect(_on_enable_sharing_pressed)
	_invite_box.add_child(_invite_share_button)
	var gap_above := Control.new()
	gap_above.custom_minimum_size = Vector2(0, 14)
	_invite_box.add_child(gap_above)
	_invite_box.add_child(HSeparator.new())
	var gap_below := Control.new()
	gap_below.custom_minimum_size = Vector2(0, 14)
	_invite_box.add_child(gap_below)
	var character_heading := Label.new()
	character_heading.text = "Your character"
	character_heading.add_theme_font_size_override("font_size", 20)
	_invite_box.add_child(character_heading)
	var name_label := Label.new()
	name_label.text = "Your name"
	name_label.tooltip_text = MP.NAME_HINT
	_invite_box.add_child(name_label)
	var name_row := HBoxContainer.new()
	name_row.add_theme_constant_override("separation", 10)
	_invite_name_edit = LineEdit.new()
	_invite_name_edit.max_length = 24
	_invite_name_edit.placeholder_text = "Player 1"
	_invite_name_edit.tooltip_text = MP.NAME_HINT
	_invite_name_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	name_row.add_child(_invite_name_edit)
	var save_name := Button.new()
	save_name.text = "Save name"
	save_name.pressed.connect(func() -> void: _backend.set_member_name(_invite_name_edit.text.strip_edges()))
	name_row.add_child(save_name)
	_invite_box.add_child(name_row)
	_invite_resume_hint = Label.new()
	_invite_resume_hint.text = "Personal resume code (don't share — use on your other devices to keep this character):"
	_invite_resume_hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_resume_hint.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_resume_hint.visible = false
	_invite_box.add_child(_invite_resume_hint)
	_invite_resume_row = HBoxContainer.new()
	_invite_resume_row.add_theme_constant_override("separation", 10)
	_invite_resume_label = Label.new()
	_invite_resume_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_resume_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_resume_label.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	_invite_resume_row.add_child(_invite_resume_label)
	_invite_resume_copy = Button.new()
	_invite_resume_copy.text = "Copy code"
	_invite_resume_copy.pressed.connect(_copy_resume_code)
	_invite_resume_row.add_child(_invite_resume_copy)
	_invite_resume_row.visible = false
	_invite_box.add_child(_invite_resume_row)
	_invite_resume_switch_hint = Label.new()
	_invite_resume_switch_hint.text = "Switch character / Enter resume code"
	_invite_resume_switch_hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_resume_switch_hint.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_resume_switch_hint.visible = false
	_invite_box.add_child(_invite_resume_switch_hint)
	_invite_resume_switch_row = HBoxContainer.new()
	_invite_resume_switch_row.add_theme_constant_override("separation", 10)
	_invite_resume_edit = LineEdit.new()
	_invite_resume_edit.placeholder_text = "Resume code"
	_invite_resume_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_resume_edit.text_submitted.connect(func(_t: String) -> void: _apply_resume_code())
	_invite_resume_switch_row.add_child(_invite_resume_edit)
	_invite_resume_apply = Button.new()
	_invite_resume_apply.text = "Apply"
	_invite_resume_apply.pressed.connect(_apply_resume_code)
	_invite_resume_switch_row.add_child(_invite_resume_apply)
	_invite_resume_switch_row.visible = false
	_invite_box.add_child(_invite_resume_switch_row)
	_invite_resume_error = Label.new()
	_invite_resume_error.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_resume_error.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_resume_error.visible = false
	_invite_box.add_child(_invite_resume_error)
	var members_gap := Control.new()
	members_gap.custom_minimum_size = Vector2(0, 6)
	_invite_box.add_child(members_gap)
	_invite_members_label = Label.new()
	_invite_members_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_invite_members_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_invite_box.add_child(_invite_members_label)
	margin.add_child(_invite_box)
	_invite_dialog.add_child(margin)
	canvas.add_child(_invite_dialog)

	_join_dialog = ConfirmationDialog.new()
	_join_dialog.title = "Join a friend's game"
	_join_dialog.ok_button_text = "Join"
	var join_box := VBoxContainer.new()
	var join_label := Label.new()
	join_label.text = MP.NAME_HINT
	join_box.add_child(join_label)
	_join_name_edit = LineEdit.new()
	_join_name_edit.max_length = 24
	_join_name_edit.text = "Player 2"
	_join_name_edit.custom_minimum_size = Vector2(360, 0)
	_join_name_edit.text_submitted.connect(func(_t: String) -> void:
		_join_dialog.hide()
		_on_join_confirmed())
	join_box.add_child(_join_name_edit)
	_join_dialog.add_child(join_box)
	_join_dialog.confirmed.connect(_on_join_confirmed)
	canvas.add_child(_join_dialog)

	_mp_countdown_timer = Timer.new()
	_mp_countdown_timer.wait_time = 0.25
	_mp_countdown_timer.autostart = true
	_mp_countdown_timer.timeout.connect(_mp_countdown_tick)
	add_child(_mp_countdown_timer)

	_mp_poll_timer = Timer.new()
	_mp_poll_timer.wait_time = MP_POLL_SEC
	_mp_poll_timer.autostart = true
	_mp_poll_timer.timeout.connect(_mp_poll_tick)
	add_child(_mp_poll_timer)

	if _backend.has_signal("poll_received"):
		_backend.poll_received.connect(_on_mp_poll_received)
		if _backend.has_signal("narration_pushed"):
			_backend.narration_pushed.connect(_on_narration_streamed)  # another player's tick, as it is written
		if _backend.has_signal("world_moving"):
			_backend.world_moving.connect(func() -> void:
				_mp_world_moving = true
				_mp_countdown_tick())
		_backend.session_gone.connect(_on_mp_session_gone)
		_backend.member_name_saved.connect(_on_member_name_saved)
		if _backend.has_signal("world_shared"):
			_backend.world_shared.connect(_on_world_shared)
	_check_join_link.call_deferred()


func _page_url() -> String:
	if OS.has_feature("web"):
		var href = JavaScriptBridge.eval("window.location.href", true)
		if href != null and str(href) != "":
			return str(href)
	return DESKTOP_PAGE_URL


func _is_persistent_world() -> bool:
	if str(_current_state.get("persistent_world", "")).strip_edges() != "":
		return true
	var level := _lock_level.strip_edges()
	if level.is_empty():
		level = _share_level.strip_edges()
	return level.begins_with("10_oakhaven") or level.begins_with("oakhaven")


func _is_persistent_world_shared() -> bool:
	return bool(_current_state.get("persistent_world_shared", true))


func _persistent_resume_code() -> String:
	var from_state := str(_current_state.get("resume_code", "")).strip_edges()
	if not from_state.is_empty():
		return from_state
	return PlayerPrefs.resume_code()


func _persistent_share_world() -> String:
	var page := _share_world.strip_edges()
	if page.is_empty() and _backend and "page_world" in _backend:
		page = str(_backend.page_world).strip_edges()
	if page.is_empty():
		page = MP.world_from_search(_page_search())
	return MP.share_world_param(page, str(_current_state.get("persistent_world", "")))


func _open_invite_dialog() -> void:
	if _backend.session_id.is_empty() and not _is_persistent_world():
		status_label.text = "Start a scene first, then open Multiplayer settings."
		return
	_mp_invited = true
	if _is_persistent_world():
		var world_id := str(_current_state.get("persistent_world", "")).strip_edges()
		if world_id.is_empty():
			world_id = "oakhaven"
		var current_level := str(_current_state.get("level_name", "")).strip_edges()
		if current_level.is_empty():
			current_level = _lock_level if not _lock_level.strip_edges().is_empty() else _share_level
		var entry_level := MP.persistent_entry_level(world_id, current_level)
		var is_shared := _is_persistent_world_shared()
		_invite_link_edit.text = MP.realm_share_link(_page_url(), entry_level, _persistent_share_world()) if is_shared else ""
		if _invite_link_row:
			_invite_link_row.visible = is_shared
		if _invite_share_button:
			_invite_share_button.visible = not is_shared
			_invite_share_button.disabled = false
			_invite_share_button.text = "Enable sharing"
		if _invite_intro_label:
			_invite_intro_label.text = (
				"Send this realm link to a friend so they can join the shared world."
				if is_shared
				else "This world is private (solo). Enable sharing to get a link friends can join."
			)
		var resume := _persistent_resume_code()
		var show_resume := not resume.is_empty()
		if _invite_resume_hint:
			_invite_resume_hint.visible = show_resume
		if _invite_resume_row:
			_invite_resume_row.visible = show_resume
		if _invite_resume_label:
			_invite_resume_label.text = resume if show_resume else ""
		if _invite_resume_switch_hint:
			_invite_resume_switch_hint.visible = true
		if _invite_resume_switch_row:
			_invite_resume_switch_row.visible = true
		if _invite_resume_edit and _invite_resume_edit.text.strip_edges().is_empty():
			_invite_resume_edit.text = ""
		if _invite_resume_error and not _resume_switch_pending:
			_invite_resume_error.visible = false
			_invite_resume_error.text = ""
	else:
		_invite_link_edit.text = MP.join_link(_page_url(), _backend.session_id)
		if _invite_link_row:
			_invite_link_row.visible = true
		if _invite_share_button:
			_invite_share_button.visible = false
		if _invite_intro_label:
			_invite_intro_label.text = "Send this link to a friend so they can join this scene."
		if _invite_resume_hint:
			_invite_resume_hint.visible = false
		if _invite_resume_row:
			_invite_resume_row.visible = false
		if _invite_resume_switch_hint:
			_invite_resume_switch_hint.visible = false
		if _invite_resume_switch_row:
			_invite_resume_switch_row.visible = false
		if _invite_resume_error:
			_invite_resume_error.visible = false
	_invite_link_label.text = _invite_link_edit.text
	_fit_invite_box()
	if _invite_name_edit.text.strip_edges().is_empty():
		var remembered := _remembered_name()
		_invite_name_edit.text = _mp_my_name if _mp_my_name != "" else (remembered if remembered != "" else "Player 1")
	_refresh_invite_members()
	_invite_dialog.popup_centered()
	_invite_dialog.reset_size()
	_invite_dialog.popup_centered()


func _fit_invite_box() -> void:
	var w := minf(560.0, get_viewport_rect().size.x - 80.0)
	if _invite_box:
		_invite_box.custom_minimum_size = Vector2(w, 0)
	# Autowrap labels need a width or they can report a huge minimum height.
	for lab in [_invite_intro_label, _invite_resume_hint, _invite_resume_switch_hint, _invite_resume_error, _invite_members_label]:
		if lab:
			lab.custom_minimum_size.x = w
	for lab in [_invite_link_label, _invite_resume_label]:
		if lab:
			lab.custom_minimum_size.x = maxf(160.0, w - 120.0)


func _on_enable_sharing_pressed() -> void:
	if _backend == null or not _backend.has_method("enable_world_sharing"):
		return
	if _invite_share_button:
		_invite_share_button.disabled = true
		_invite_share_button.text = "Enabling..."
	_backend.enable_world_sharing()


func _on_world_shared(world_id: String) -> void:
	_current_state["persistent_world_shared"] = true
	if not world_id.strip_edges().is_empty():
		_current_state["persistent_world"] = world_id.strip_edges()
	var wid := str(_current_state.get("persistent_world", "")).strip_edges()
	var current_level := str(_current_state.get("level_name", "")).strip_edges()
	var entry_level := MP.persistent_entry_level(wid, current_level)
	_invite_link_edit.text = MP.realm_share_link(_page_url(), entry_level, _persistent_share_world())
	if _invite_link_label:
		_invite_link_label.text = _invite_link_edit.text
	if _invite_link_row:
		_invite_link_row.visible = true
	if _invite_share_button:
		_invite_share_button.visible = false
		_invite_share_button.disabled = false
	if _invite_intro_label:
		_invite_intro_label.text = "Send this realm link to a friend so they can join the shared world."
	_fit_invite_box()
	if _invite_dialog and _invite_dialog.visible:
		_invite_dialog.reset_size()
	var resume := _persistent_resume_code()
	if not resume.is_empty():
		_sync_resume_query(resume)
	status_label.text = "World sharing enabled."


func _copy_invite_link() -> void:
	DisplayServer.clipboard_set(_invite_link_edit.text)
	status_label.text = "Realm link copied." if _is_persistent_world() else "Invite link copied."


func _copy_resume_code() -> void:
	var resume := _persistent_resume_code()
	if resume.is_empty():
		return
	DisplayServer.clipboard_set(resume)
	status_label.text = "Resume code copied."


func _apply_resume_code() -> void:
	if _invite_resume_edit == null:
		return
	var code := _invite_resume_edit.text.strip_edges().to_upper()
	if code.is_empty():
		status_label.text = "Enter a resume code first."
		return
	if _invite_resume_error:
		_invite_resume_error.visible = false
		_invite_resume_error.text = ""
	var level := str(_current_state.get("level_name", "")).strip_edges()
	if level.is_empty():
		level = str(_current_state.get("persistent_world", "")).strip_edges()
	if level.is_empty():
		level = _share_level if not _share_level.is_empty() else _lock_level
	if level.is_empty():
		status_label.text = "Start the realm first, then switch resume code."
		return
	_resume_switch_pending = true
	status_label.text = "Loading that character..."
	if _backend and _backend.has_method("switch_persistent_resume"):
		_backend.switch_persistent_resume(level, code)
	else:
		PlayerPrefs.save_resume_code(code)
		if _invite_dialog:
			_invite_dialog.hide()
		_start_session_at(level)


func _resume_query_from_search(search: String) -> String:
	return PlayerPrefs.resume_from_search(search)


func _search_with_resume(search: String, code: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	var parts: PackedStringArray = []
	var found := false
	if not q.is_empty():
		for part in q.split("&", false):
			if part.is_empty():
				continue
			var kv := part.split("=", true, 1)
			var key := PlayerPrefs.decode_query_value(kv[0]).strip_edges()
			if key == "resume":
				found = true
				if not code.is_empty():
					parts.append("resume=" + code.uri_encode())
			else:
				parts.append(part)
	if not found and not code.is_empty():
		parts.append("resume=" + code.uri_encode())
	var world := _persistent_share_world() if (_is_persistent_world_shared() or not _share_world.strip_edges().is_empty()) else ""
	if not world.is_empty():
		var has_world := false
		for existing in parts:
			var world_kv := existing.split("=", true, 1)
			if PlayerPrefs.decode_query_value(world_kv[0]).strip_edges() == "world":
				has_world = true
				break
		if not has_world:
			parts.append("world=" + world.uri_encode())
	if parts.is_empty():
		return ""
	return "?" + "&".join(parts)


func _sync_resume_query(code: String) -> void:
	if not OS.has_feature("web"):
		return
	var next := _search_with_resume(_page_search(), code.strip_edges().to_upper())
	var path_js := "window.location.pathname + " + JSON.stringify(next)
	JavaScriptBridge.eval("history.replaceState(null, '', %s)" % path_js, true)


func _refresh_invite_members() -> void:
	if _invite_members_label == null:
		return
	var names := PackedStringArray()
	if _is_persistent_world():
		var objects = _current_state.get("objects", {})
		if objects is Dictionary:
			for key in objects:
				var obj = objects[key]
				if not (obj is Dictionary):
					continue
				var state := str(obj.get("state", ""))
				var at := state.findn("ControlledBy")
				if at < 0:
					continue
				var rest := state.substr(at + "ControlledBy".length()).strip_edges()
				if not rest.begins_with(":"):
					continue
				var who := rest.substr(1).split(";")[0].split(",")[0].split("(")[0].strip_edges().trim_suffix(".")
				if who != "" and not names.has(who):
					names.append(who)
		if names.is_empty():
			for m in _mp_last.get("members", []):
				var n := str(m.get("name", ""))
				if n != "":
					names.append(n)
		_invite_members_label.text = ("Players: " + ", ".join(names)) if not names.is_empty() else ""
		return
	for m in _mp_last.get("members", []):
		names.append("%s (%s)" % [str(m.get("name", "")), "host" if m.get("host", false) else "guest"])
	_invite_members_label.text = ("Players: " + ", ".join(names)) if not names.is_empty() else ""


## The name used last time in a shared game (kept on this device).
func _remembered_name() -> String:
	if _backend and _backend.has_method("saved_player_name"):
		return str(_backend.saved_player_name())
	return ""


func _remember_name(player_name: String) -> void:
	if player_name != "" and _backend and _backend.has_method("save_player_name"):
		_backend.save_player_name(player_name)


func _on_member_name_saved(saved: String) -> void:
	_mp_my_name = saved
	_remember_name(saved)
	var typed := _invite_name_edit.text.strip_edges() if _invite_name_edit else saved
	if typed != "" and typed != saved:
		# The server keeps letters, digits, spaces and - _ ' . only, up to 24 characters.
		status_label.text = "Name saved as %s (letters, digits, spaces and - _ ' . only, up to 24)." % saved
		_invite_name_edit.text = saved
	else:
		status_label.text = "Name saved: %s" % saved


## Opening the page with ?join=<id> asks for a name, then joins that game.
func _check_join_link() -> void:
	if not OS.has_feature("web"):
		return
	var sid := MP.join_id_from_search(_page_search())
	if sid.is_empty():
		return
	JavaScriptBridge.eval("history.replaceState(null, '', window.location.pathname)", true)
	_join_session_id = sid
	var remembered := _remembered_name()
	if remembered != "":
		_join_name_edit.text = remembered
	_join_dialog.popup_centered(Vector2i(420, 160))
	_join_name_edit.grab_focus()


func _on_join_confirmed() -> void:
	if _join_session_id.is_empty():
		return
	var sid := _join_session_id
	_join_session_id = ""
	_editor_return_level = ""
	_current_state = {}
	_mp_last = {}
	_mp_seen_edit_version = 0
	_mp_my_name = _join_name_edit.text.strip_edges()
	_remember_name(_mp_my_name)
	if play_level_picker:
		play_level_picker.hide()
	if intro_screen:
		intro_screen.hide()
	_show_game_ui()
	status_label.text = "Joining your friend's game..."
	_join_request_pending = true
	_mp_joining = true
	_backend.join_session(sid, _mp_my_name)


var _mp_chain_running := false
var _mp_world_moving := false


## This player's body: the server tracks it by ControlledBy; older levels use PlayerBody.
func _my_body_key() -> String:
	var you = _current_state.get("you", null)
	if you is Dictionary and str(you.get("body", "")) != "":
		return str(you.get("body"))
	var objects = _current_state.get("objects", {})
	if objects is Dictionary and _mp_my_name != "":
		var found := MP.body_for(objects, _mp_my_name)
		if found != "":
			return found
	return "PlayerBody"


func _mp_reset_local() -> void:
	_mp_chain_running = false
	_mp_deadline_ms = 0
	_mp_joining = false
	_join_request_pending = false
	_multiplayer = false
	_mp_invited = false
	_mp_last = {}
	_mp_seen_edit_version = 0
	_last_world_version = -1


func _wall_ms() -> int:
	return int(Time.get_unix_time_from_system() * 1000.0)


## Keep the server's deadline and this client's offset to the server clock. The offset is the
## smallest (server_time - arrival) seen, i.e. the sample with the least network delay.
func _mp_sync_clock(state: Dictionary) -> void:
	if not state.has("server_time_ms"):
		return
	var off := MP.clock_offset(state, _wall_ms())
	if not _mp_clock_offset_set or off > _mp_clock_offset:
		_mp_clock_offset = off
		_mp_clock_offset_set = true
	_mp_deadline_ms = int(state.get("tick_deadline_ms", 0))


## Back on the tab (focus or visible again): refresh the state and the countdown at once.
func _on_tab_back() -> void:
	_mp_clock_offset_set = false  # estimate the offset again from fresh responses
	_mp_countdown_tick()
	if _backend.session_id.is_empty():
		return
	if (_multiplayer or _mp_invited) and _backend.has_method("poll_state"):
		if not (_backend.has_method("socket_resync") and _backend.socket_resync()):
			_backend.poll_state()


func _notification(what: int) -> void:
	if what == NOTIFICATION_APPLICATION_FOCUS_IN or what == NOTIFICATION_WM_WINDOW_FOCUS_IN:
		_on_tab_back()


func _setup_tab_visibility() -> void:
	if not OS.has_feature("web"):
		return
	_mp_focus_cb = JavaScriptBridge.create_callback(func(_args: Array) -> void: _on_tab_back())
	var doc = JavaScriptBridge.get_interface("document")
	if doc != null:
		doc.addEventListener("visibilitychange", _mp_focus_cb)
	var win = JavaScriptBridge.get_interface("window")
	if win != null:
		win.addEventListener("focus", _mp_focus_cb)


## The shared countdown (every player counts down to the server's tick deadline) and the join
## indicator, above the prompt.
func _mp_countdown_tick() -> void:
	if not _multiplayer or input_buffer == null or not input_buffer.is_visible_in_tree():
		if _mp_countdown_shown:
			_show_live_countdown("")
			_mp_countdown_shown = false
		return
	var remaining := MP.remaining_to_deadline(_mp_deadline_ms, _mp_clock_offset, _wall_ms())
	# Deadline reached, or none armed while the chain runs: the server is playing the tick.
	var moving := _mp_world_moving or remaining == 0 or (remaining < 0 and _mp_chain_running)
	var has_next_action := ChainTiming.live_move_queued(str(_current_state.get("suggestion", "")))
	var text := MP.status_text(remaining, moving, MP.waiting_names(_mp_last, _mp_my_name), _mp_joining, has_next_action)
	_show_live_countdown(text)
	_mp_countdown_shown = text != ""


func _mp_poll_tick() -> void:
	if not (_multiplayer or _mp_invited) or _backend.session_id.is_empty():
		return
	if play_level_picker and play_level_picker.visible:
		return
	if _backend.has_method("ensure_socket"):
		_backend.ensure_socket()
		if _backend.socket_connected() or not _backend.socket_failed():
			return  # server push replaces polling while the socket works
	if _backend.has_method("is_turn_busy") and _backend.is_turn_busy():
		return
	_backend.poll_state()


func _on_mp_poll_received(state: Dictionary) -> void:
	if _backend.session_id.is_empty():
		return
	hotkeys.apply_server_slots(state.get("hotkeys"))
	if MP.is_multiplayer(state) and MP.should_apply(state, _current_state):
		_on_state_received(state)
	else:
		if debug_screen and debug_screen.has_method("refresh_if_open"):
			debug_screen.refresh_if_open()
		_show_mp_notices(_mp_observe(state))


func _on_mp_session_gone(message: String) -> void:
	if not _multiplayer:
		return
	_mp_reset_local()
	status_label.text = message


## Records members, pending and the last edit; returns the notices for what changed.
func _mp_observe(state: Dictionary) -> Array[String]:
	if not state.has("members"):
		return []
	var you = state.get("you", null)
	if you is Dictionary and str(you.get("name", "")) != "":
		_mp_my_name = str(you.get("name"))
	var notes: Array[String] = MP.notices(_mp_last, state, _mp_my_name, _mp_seen_edit_version)
	var was_multiplayer := _multiplayer
	_multiplayer = MP.is_multiplayer(state)
	if _multiplayer and not was_multiplayer:
		# The server clock takes over: drop the single-player chain countdown, so empty Enter and
		# the status line follow the shared clock only.
		_chain_token += 1
		_chain_pending_text = ""
		_chain_paused = false
	_mp_chain_running = str(state.get("pending_actions", "")) != ""
	_mp_world_moving = false
	_mp_sync_clock(state)
	_mp_joining = MP.is_joining(state)
	var edit = state.get("last_edit", null)
	if edit is Dictionary:
		_mp_seen_edit_version = maxi(_mp_seen_edit_version, int(edit.get("edit_version", 0)))
	_mp_last = {"members": state.get("members", []), "pending": state.get("pending", []), "last_edit": edit}
	_refresh_invite_members()
	return notes


func _show_mp_notices(notes: Array[String]) -> void:
	if notes.is_empty() or status_label == null:
		return
	status_label.text = " ".join(PackedStringArray(notes))
	var edits := notes.filter(func(n: String) -> bool: return n.begins_with("Scene edited by "))
	if not edits.is_empty():
		_show_mp_banner(" ".join(PackedStringArray(edits)))


const MP_BANNER_SEC := 8.0
var _mp_banner: PanelContainer
var _mp_banner_label: Label
var _mp_banner_token := 0


## Top banner for "Scene edited by …": readable at narrow widths, stays MP_BANNER_SEC seconds.
func _setup_mp_banner() -> void:
	var layer := CanvasLayer.new()
	layer.layer = 20
	add_child(layer)
	_mp_banner = PanelContainer.new()
	_mp_banner.anchor_left = 0.1
	_mp_banner.anchor_right = 0.9
	_mp_banner.offset_top = 8.0
	_mp_banner.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var box := StyleBoxFlat.new()
	box.bg_color = Color(0.08, 0.06, 0.02, 0.92)
	box.border_color = Color(1, 0.84, 0.35)
	box.set_border_width_all(2)
	box.set_corner_radius_all(8)
	box.set_content_margin_all(10)
	_mp_banner.add_theme_stylebox_override("panel", box)
	_mp_banner_label = Label.new()
	_mp_banner_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_mp_banner_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_mp_banner_label.add_theme_font_size_override("font_size", 22)
	_mp_banner_label.add_theme_color_override("font_color", Color(1, 0.92, 0.55))
	_mp_banner.add_child(_mp_banner_label)
	_mp_banner.visible = false
	layer.add_child(_mp_banner)


func _show_mp_banner(text: String) -> void:
	if _mp_banner == null:
		return
	_mp_banner_label.text = text
	_mp_banner.visible = true
	_mp_banner_token += 1
	var token := _mp_banner_token
	await get_tree().create_timer(MP_BANNER_SEC).timeout
	if token == _mp_banner_token and is_instance_valid(_mp_banner):
		_mp_banner.visible = false
