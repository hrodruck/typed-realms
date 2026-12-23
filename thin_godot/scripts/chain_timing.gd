extends RefCounted

## Tick-chain reaction window and its status lines. Pure logic (no nodes), easy to test.

const MAX_PENDING_CHARS := 60
## Same wait text the server writes into pending_actions when the player held still.
const LIVE_WAIT_PENDING := "wait (no new command from the player this tick; they hold still)"


## How long the next tick waits once the tick is on screen: exactly the server's window.
## 0 stays 0 (no window).
static func window_ms(server_ms: int, _narration: String) -> int:
	if server_ms <= 0:
		return 0
	return server_ms


static func short_pending(pending: String) -> String:
	var one_line := pending.strip_edges().replace("\n", " ")
	if one_line.length() > MAX_PENDING_CHARS:
		return one_line.substr(0, MAX_PENDING_CHARS - 1) + "…"
	return one_line


static func countdown_text(remaining_ms: int, pending: String) -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	return "Next in %ds: %s  (any key to pause, Enter to go, Esc to stop)" % [secs, short_pending(pending)]


## True when a live-clock tick has a real next action queued (not idle, and not the
## automatic "wait" the server inserts when the player sent nothing).
static func live_move_queued(pending: String) -> bool:
	var p := pending.strip_edges()
	return p != "" and p != LIVE_WAIT_PENDING


## Live-clock realms: the world moves on whether the player typed or not.
## `queued` is true when a next action is already lined up (empty Enter continues it).
static func live_countdown_text(remaining_ms: int, queued: bool = false) -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	if queued:
		return "The world moves in %ds. Press Enter to continue now, or type to change course." % secs
	return "The world moves in %ds. Type your move, or press Enter to wait." % secs


static func paused_text(pending: String) -> String:
	return "Chain paused. Enter to continue, Esc to stop. Next: %s" % short_pending(pending)
