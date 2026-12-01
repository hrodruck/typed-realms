extends Node

## Reads GET /sessions/{id}/narration?request_id=... while a turn is being played and emits
## the narration as the server writes it. NDJSON lines: {"text": <whole text so far>}, then
## {"done": true}. Best effort: if it fails, the turn's /command answer still shows everything.

signal text_received(text: String)

const TIMEOUT_SEC := 150.0

var _http: HTTPClient = null
var _path := ""
var _headers: PackedStringArray = []
var _buffer := PackedByteArray()
var _requested := false
var _elapsed := 0.0


## Splits a buffer into complete NDJSON lines. Returns {"texts": [...], "done": bool, "rest": bytes}.
## Pure, for tests.
static func parse_lines(buffer: PackedByteArray) -> Dictionary:
	var texts: Array[String] = []
	var done := false
	var start := 0
	for i in buffer.size():
		if buffer[i] != 10:  # "\n"
			continue
		var line := buffer.slice(start, i).get_string_from_utf8().strip_edges()
		start = i + 1
		if line.is_empty():
			continue
		var json = JSON.parse_string(line)
		if json is Dictionary:
			if json.get("text") is String:
				texts.append(json["text"])
			if json.get("done", false):
				done = true
	return {"texts": texts, "done": done, "rest": buffer.slice(start)}


func is_active() -> bool:
	return _http != null


func start(backend_url: String, session_id: String, request_id: String, headers: PackedStringArray) -> void:
	stop()
	var secure := backend_url.begins_with("https://")
	var host := backend_url.trim_prefix("https://").trim_prefix("http://")
	var port := -1
	var slash := host.find("/")
	var prefix := ""
	if slash >= 0:
		prefix = host.substr(slash).trim_suffix("/")
		host = host.substr(0, slash)
	var colon := host.rfind(":")
	if colon > 0 and host.substr(colon + 1).is_valid_int():
		port = int(host.substr(colon + 1))
		host = host.substr(0, colon)
	_path = "%s/sessions/%s/narration?request_id=%s" % [prefix, session_id.uri_encode(), request_id.uri_encode()]
	_headers = headers
	_http = HTTPClient.new()
	_http.blocking_mode_enabled = false
	_buffer = PackedByteArray()
	_requested = false
	_elapsed = 0.0
	var err := _http.connect_to_host(host, port, TLSOptions.client() if secure else null)
	if err != OK:
		stop()
		return
	set_process(true)


func stop() -> void:
	if _http != null:
		_http.close()
	_http = null
	set_process(false)


func _ready() -> void:
	set_process(false)


func _process(delta: float) -> void:
	if _http == null:
		return
	_elapsed += delta
	if _elapsed > TIMEOUT_SEC:
		stop()
		return
	_http.poll()
	match _http.get_status():
		HTTPClient.STATUS_RESOLVING, HTTPClient.STATUS_CONNECTING, HTTPClient.STATUS_REQUESTING:
			return
		HTTPClient.STATUS_CONNECTED:
			if not _requested:
				_requested = true
				if _http.request(HTTPClient.METHOD_GET, _path, _headers) != OK:
					stop()
			elif not _http.has_response():
				stop()  # the server closed the response
		HTTPClient.STATUS_BODY:
			if _http.get_response_code() != 200:
				stop()
				return
			var chunk := _http.read_response_body_chunk()
			if chunk.is_empty():
				return
			_buffer.append_array(chunk)
			var parsed := parse_lines(_buffer)
			_buffer = parsed["rest"]
			var texts: Array = parsed["texts"]
			if not texts.is_empty():
				text_received.emit(texts[-1])
			if parsed["done"]:
				stop()
		_:
			stop()  # disconnected or an error
