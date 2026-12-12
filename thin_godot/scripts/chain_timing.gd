extends RefCounted

## Tick-chain reaction window and its status lines. Pure logic (no nodes), easy to test.

const MAX_PENDING_CHARS := 60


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


## Live-clock realms: the world moves on whether the player typed or not.
static func live_countdown_text(remaining_ms: int) -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	return "The world moves in %ds. Send your move now (Enter on an empty box to wait)." % secs


static func paused_text(pending: String) -> String:
	return "Chain paused. Enter to continue, Esc to stop. Next: %s" % short_pending(pending)
