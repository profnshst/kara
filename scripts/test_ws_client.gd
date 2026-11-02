extends SceneTree

var ws := WebSocketPeer.new()
var waited := 0.0
var connected := false

func _process(delta: float) -> bool:
	waited += delta
	ws.poll()
	var rs := ws.get_ready_state()
	if rs == WebSocketPeer.STATE_OPEN:
		if not connected:
			connected = true
			print("CLIENT CONNECTED")
		while ws.get_available_packet_count() > 0:
			var data := ws.get_packet().get_string_from_utf8()
			var msg: Variant = JSON.parse_string(data)
			if msg is Dictionary and msg.get("type") == "state":
				print("CLIENT GOT STATE: ", str(msg.get("state")))
				if msg.get("state") == "thinking":
					print("CLIENT OK")
					ws.close()
					quit()
					return true
	elif rs == WebSocketPeer.STATE_CLOSED and waited > 0.5 and reconnect_due():
		ws.connect_to_url("ws://127.0.0.1:9876")
	if waited > 12.0:
		print("CLIENT TIMEOUT")
		quit()
		return true
	return false

var last_attempt := -1.0

func reconnect_due() -> bool:
	if int(waited) != last_attempt:
		last_attempt = int(waited)
		return true
	return false
