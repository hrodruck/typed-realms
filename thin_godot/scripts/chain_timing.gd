extends RefCounted

## Tick-chain reaction window and its status lines. Pure logic (no nodes), easy to test.

const READ_MS_PER_CHAR := 15  # reading allowance added to the server's window, per narration character
const READ_MAX_MS := 3000
const MAX_PENDING_CHARS := 60
const CATCHUP_BASE_MS := 500
const CATCHUP_MAX_MS := 3000


## How long the next tick waits once the tick is on screen: the server's window plus time to
## read the narration. 0 stays 0 (no window).
static func window_ms(server_ms: int, narration: String) -> int:
	if server_ms <= 0:
		return 0
	return server_ms + mini(narration.length() * READ_MS_PER_CHAR, READ_MAX_MS)


## How long a tick the server played while this tab was in the background stays on screen when
## the client catches up: a short beat plus reading time, capped.
static func catchup_ms(narration: String) -> int:
	return mini(CATCHUP_BASE_MS + narration.length() * READ_MS_PER_CHAR, CATCHUP_MAX_MS)


static func catchup_text(done: int, total: int) -> String:
	return "Catching up on the chain (%d of %d)…  (Enter to skip ahead)" % [done, total]


static func short_pending(pending: String) -> String:
	var one_line := pending.strip_edges().replace("\n", " ")
	if one_line.length() > MAX_PENDING_CHARS:
		return one_line.substr(0, MAX_PENDING_CHARS - 1) + "…"
	return one_line


static func countdown_text(remaining_ms: int, pending: String) -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	return "Next in %ds: %s  (any key to pause, Enter to go, Esc to stop)" % [secs, short_pending(pending)]


## Matches the server's LIVE_CLOCK_WAIT ("wait (no new command from the player this tick; they hold still)").
const LIVE_CLOCK_WAIT_PREFIX := "wait (no new command"


static func is_hold_still(pending: String) -> bool:
	return pending.strip_edges().to_lower().begins_with(LIVE_CLOCK_WAIT_PREFIX)


## Live-clock realms: the world moves on whether the player typed or not.
## Empty Enter or a lapsed window continues whatever is queued: leftover command steps, or a
## wait if nothing is queued.
static func live_countdown_text(remaining_ms: int, pending: String = "") -> String:
	var secs := maxi(ceili(remaining_ms / 1000.0), 1)
	if not pending.strip_edges().is_empty() and not is_hold_still(pending):
		return "The world moves in %ds. Next: %s  (Enter to go, or type a new command)" % [secs, short_pending(pending)]
	return "The world moves in %ds. Send your move now (Enter on an empty box to wait)." % secs


static func paused_text(pending: String) -> String:
	return "Chain paused. Enter to continue, Esc to stop. Next: %s" % short_pending(pending)
