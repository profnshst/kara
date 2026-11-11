extends SceneTree

# Проверка горячей клавиши чата (chat_key), приходящей с моста.
#
# ВАЖНО: сцена ГЕРМЕТИЧНА — поднимает СВОЙ WebSocket-сервер на своём порту и
# сама отправляет окну настройки. Раньше сцена лезла на живой мост владельца
# (127.0.0.1:9876) и зависела от текущей настройки chat_key: она могла получить
# чужое сообщение или подменить состояние работающей Кары. Так проверки делать
# нельзя (замечание лида 11.11.2026).
#
# Что проверяем: клавиша из настроек открывает/закрывает диалог, когда фокус на
# аватаре, и НЕ мешает вводу, когда диалог открыт; чужая клавиша не открывает.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_key.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19887
const TOKEN := "e2e-token"

var preview: Node
var server := TCPServer.new()
var peer: WebSocketPeer = null
var stage := 0
var wait := 0.0
var fails: Array[String] = []


func _initialize() -> void:
	# Свой мост: живой мост владельца (9876) не трогаем.
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", TOKEN)
	if server.listen(PORT, "127.0.0.1") != OK:
		printerr("[test] не удалось занять порт %d" % PORT)
		quit(1)
		return
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)
	print("[test] preview instantiated, свой мост на порту %d" % PORT)


func _pump() -> void:
	while server.is_connection_available():
		var conn := server.take_connection()
		if conn == null:
			continue
		peer = WebSocketPeer.new()
		if peer.accept_stream(conn) != OK:
			printerr("[test] accept_stream не прошёл")
	if peer != null:
		peer.poll()


func _send(payload: Dictionary) -> void:
	if peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN:
		peer.send_text(JSON.stringify(payload))


func _press_to_avatar(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	preview.get_viewport().push_input(ev)


func _press_global(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	Input.parse_input_event(ev)


func _press_into_chat(key: Key) -> void:
	# Клавиша, набранная В окне чата (как у человека, который в нём работает):
	# событие идёт в окно чата, а не в главное, и перехватываться аватаром не должно.
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	var chat := _chat()
	if chat != null:
		chat.push_input(ev)


func _check(label: String, ok: bool) -> void:
	print("[test] %s: %s" % [label, "PASS" if ok else "FAIL"])
	if not ok:
		fails.append(label)


func _chat() -> Window:
	return preview.get("chat_win")


func _process(delta: float) -> bool:
	_pump()
	wait -= delta
	match stage:
		0:
			# Ждём соединение с НАШИМ сервером и сами присылаем настройки.
			if peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and preview.get("bridge_online"):
				_send({"type": "settings", "settings": {"chat_key": "x", "see_hotkey": "f10", "clip_hotkey": "f8"}})
				print("[test] настройки отправлены своим мостом (chat=x)")
				_next(0.3)
			elif wait < -10.0:
				_check("свой мост поднялся", false)
				return _finish()
		1:
			if wait <= 0.0:
				_check("chat_key=x принят от своего моста", preview.get("chat_key") == "x")
				_press_to_avatar(KEY_X)
				_next(0.4)
		2:
			if wait <= 0.0:
				_check("x (фокус на аватаре) открывает чат", _chat() != null and _chat().visible)
				# Как у человека: он работает В окне чата. Явно поднимаем окно и
				# ставим фокус в поле ввода — иначе горячая клавиша уходит в
				# главное окно и вопрос «не мешает ли ввод» проверить нельзя.
				if _chat() != null:
					_chat().move_to_foreground()
				var input: Variant = preview.get("chat_input")
				if input != null:
					(input as TextEdit).grab_focus()
				_next(0.4)
		3:
			if wait <= 0.0:
				_press_into_chat(KEY_X)
				_next(0.4)
		4:
			if wait <= 0.0:
				_check("x, набранный в окне чата, не закрывает его (клавиша уходит в ввод)",
					_chat() != null and _chat().visible)
				_press_global(KEY_ESCAPE)
				_next(0.4)
		5:
			if wait <= 0.0:
				_check("esc закрывает чат", _chat() != null and not _chat().visible)
				_press_to_avatar(KEY_C)
				_next(0.4)
		6:
			if wait <= 0.0:
				_check("c (фокус на аватаре) не открывает чат", _chat() != null and not _chat().visible)
				_press_to_avatar(KEY_X)
				_next(0.4)
		7:
			if wait <= 0.0:
				_check("x снова открывает чат", _chat() != null and _chat().visible)
				_press_to_avatar(KEY_X)
				_next(0.4)
		8:
			if wait <= 0.0:
				_check("x снова закрывает чат (toggle)", _chat() != null and not _chat().visible)
				return _finish()
	return false


func _next(delay: float) -> void:
	stage += 1
	wait = delay


func _finish() -> bool:
	if peer != null:
		peer.close()
	server.stop()
	if fails.is_empty():
		print("[test] ALL PASS")
	else:
		print("[test] FAILED: ", fails)
	preview.queue_free()
	quit(0 if fails.is_empty() else 1)
	return true
