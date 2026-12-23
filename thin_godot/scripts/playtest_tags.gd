extends RefCounted

## Playtest tags from the page query string. Pure parsing so tests can call it headless.
## The web client caches the result for the lifetime of the page and sends it on POST /sessions.

const STRING_KEYS := ["participant", "cohort", "source", "brief"]
const CONSENT_TRUE := ["1", "true", "yes", "on"]
const CONSENT_FALSE := ["0", "false", "no", "off"]


## Decode one application/x-www-form-urlencoded token: '+' is a space, then percent-decoding.
static func decode_query_value(raw: String) -> String:
	return raw.replace("+", " ").uri_decode()


## Tags present in a query such as "?participant=p01&consent=yes&join=...".
## participant/cohort/source/brief: trimmed non-empty strings. consent: true/false when the
## value is a known flag, omitted otherwise. Blank or missing values are left out.
## Other keys (including join) are ignored.
static func parse_query(search: String) -> Dictionary:
	var out := {}
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return out
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		var key := decode_query_value(kv[0]).strip_edges()
		var value := decode_query_value(kv[1] if kv.size() == 2 else "").strip_edges()
		if key in STRING_KEYS:
			if not value.is_empty():
				out[key] = value
		elif key == "consent":
			var flag := value.to_lower()
			if flag in CONSENT_TRUE:
				out["consent"] = true
			elif flag in CONSENT_FALSE:
				out["consent"] = false
	return out
