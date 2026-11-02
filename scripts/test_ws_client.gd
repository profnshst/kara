extends SceneTree

# Проверка связи с ядром из настоящего Godot-клиента.
# Клиент обязан прислать заголовок X-Kara-Token: значение берётся из
# переменной окружения KARA_BRIDGE_TOKEN, иначе из bridge.token в каталоге данных.
#
# Запуск:
#   godot --headless --path <проект> --script scripts/test_ws_client.gd
# Ожидаемо: CLIENT CONNECTED и получение состояния. Без токена — CLIENT REJECTED.

var ws := WebSocketPeer.new()
var waited := 0.0
var connected := false

func _initialize() -> void:
	var host := OS.get_environment("KARA_BRIDGE_HOST")
	if host == "":
		host = "127.0.0.1"
	var port := OS.get_environment("KARA_BRIDGE_PORT")
	if port == "":
		port = "9876"
	var token := _token()
	if token != "":
		ws.handshake_headers = PackedStringArray(["X-Kara-Token: " + token])
	print("CLIENT: подключение к ws://%s:%s, токен %s" % [host, port, ("есть" if token != "" else "ОТСУТСТВУЕТ")])
	ws.connect_to_url("ws://%s:%s" % [host, port])

func _token() -> String:
	var from_env := OS.get_environment("KARA_BRIDGE_TOKEN")
	if from_env != "":
		return from_env
	var base := OS.get_environment("LOCALAPPDATA")
	if base == "":
		return ""
	var file := FileAccess.open(base + "/Kara/bridge.token", FileAccess.READ)
	if file == null:
		return ""
	return file.get_as_text().strip_edges()

func _process(delta: float) -> bool:
	waited += delta
	ws.poll()
	var state := ws.get_ready_state()
	if state == WebSocketPeer.STATE_OPEN:
		if not connected:
			connected = true
			print("CLIENT CONNECTED")
		while ws.get_available_packet_count() > 0:
			var data := ws.get_packet().get_string_from_utf8()
			var msg: Variant = JSON.parse_string(data)
			if msg is Dictionary and msg.get("type") == "state":
				print("CLIENT GOT STATE: ", str(msg.get("state")))
				print("CLIENT OK")
				ws.close()
				quit(0)
				return true
	elif state == WebSocketPeer.STATE_CLOSED:
		if connected:
			print("CLIENT REJECTED: сервер закрыл соединение")
			quit(1)
			return true
		if waited > 6.0:
			print("CLIENT REJECTED: соединение не установлено")
			quit(1)
			return true
	if waited > 15.0:
		print("CLIENT TIMEOUT")
		quit(2)
		return true
	return false
