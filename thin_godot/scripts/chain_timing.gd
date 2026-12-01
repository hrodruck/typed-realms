extends RefCounted

## Tick-chain reaction window and its status lines. Pure logic (no nodes), easy to test.

const READ_MS_PER_CHAR := 15  # reading allowance added to the server's window, per narration character
const READ_MAX_MS := 3000
const RESUME_GRACE_MS := 1500  # after the player clears the box, the chain resumes after this
const MAX_PENDING_CHARS := 60


## How long the next tick waits once the tick is on screen: the server's window plus time to
## read the narration. 0 stays 0 (no window).
static func window_ms(server_ms: int, narration: String) -> int:
	if server_ms <= 0:
		return 0
	return server_ms + mini(narration.length() * READ_MS_PER_CHAR, READ_MAX_MS)


static func short_pending(pending: String) -> String:
	var one_line := pending.strip_edges().replace("\n", " ")
	if one_line.length() > MAX_PENDING_CHARS:
		return one_line.substr(0, MAX_PENDING_CHARS - 1) + "…"
	return one_line


static func countdown_text(remaining_ms: int, pending: String) -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	return "Next in %ds: %s  (type to pause, Esc to stop)" % [secs, short_pending(pending)]


static func paused_text(pending: String) -> String:
	return "Chain paused, you're typing. Enter replaces it; clear the box to resume. Next: %s" % short_pending(pending)
