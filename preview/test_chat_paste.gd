extends SceneTree

# Проверка вставки из буфера (картинка + текст), приходящей с моста.
#
# ВАЖНО: сцена ГЕРМЕТИЧНА — поднимает СВОЙ WebSocket-сервер на своём порту,
# сама отправляет настройки и сама отвечает на запрос вставки, как это делало бы
# ядро. Раньше сцена лезла на живой мост владельца (127.0.0.1:9876) и зависела от
# текущей настройки chat_key; так проверки делать нельзя (замечание лида
# 11.11.2026): сцена не должна трогать работающую Кару.
#
# Что проверяем: запрос вставки доходит до ядра, ответ с картинкой прикладывает
# файл и показывает кнопку вложений, ответ с текстом вставляет текст в поле.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_paste.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19888
const TOKEN := "e2e-token"
#: Файл-«картинка» для ответа на вставку: создаём сами в каталоге данных.
const PROBE_IMAGE := "user://paste_probe.png"

var preview: Node
var server := TCPServer.new()
var peer: WebSocketPeer = null
var stage := 0
var wait := 0.0
var fails: Array[String] = []
var probe_path := ""
var answered := false


func _initialize() -> void:
	# Свой мост: живой мост владельца (9876) не трогаем.
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", TOKEN)
	if server.listen(PORT, "127.0.0.1") != OK:
		printerr("[test] не удалось занять порт %d" % PORT)
		quit(1)
		return
	# Небольшая настоящая картинка: её и «вставит» ядро-заглушка.
	var img := Image.create(4, 4, false, Image.FORMAT_RGBA8)
	img.fill(Color(0.2, 0.6, 0.9))
	if img.save_png(PROBE_IMAGE) != OK:
		printerr("[test] не удалось сохранить %s" % PROBE_IMAGE)
	probe_path = ProjectSettings.globalize_path(PROBE_IMAGE)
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
	if peer == null:
		return
	peer.poll()
	# Как ядро: на запрос вставки отвечаем картинкой из «буфера».
	while peer.get_available_packet_count() > 0:
		var data := peer.get_packet().get_string_from_utf8()
		var json := JSON.new()
		if json.parse(data) != OK:
			continue
		var msg: Variant = json.data
		if msg is Dictionary and str((msg as Dictionary).get("type", "")) == "chat_clipboard_paste":
			print("[test] свой мост получил запрос вставки — отвечаю картинкой")
			answered = true
			_send({"type": "chat_clipboard_paste_result", "kind": "image", "path": probe_path})


func _send(payload: Dictionary) -> void:
	if peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN:
		peer.send_text(JSON.stringify(payload))


func _check(label: String, ok: bool) -> void:
	print("[test] %s: %s" % [label, "PASS" if ok else "FAIL"])
	if not ok:
		fails.append(label)


func _chat_files() -> int:
	var f: Variant = preview.get("chat_files")
	return (f as PackedStringArray).size()


func _process(delta: float) -> bool:
	_pump()
	wait -= delta
	match stage:
		0:
			if peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and preview.get("bridge_online"):
				_send({"type": "settings", "settings": {"chat_key": "c", "see_hotkey": "f10", "clip_hotkey": "f8"}})
				preview._chat_open(false)
				preview.ws.send_text(JSON.stringify({"type": "chat_clipboard_paste"}))
				print("[test] paste request sent (свой мост)")
				_next(0.3)
			elif wait < -10.0:
				_check("свой мост поднялся и онлайн", false)
				return _finish()
		1:
			if _chat_files() >= 1:
				var files: Variant = preview.get("chat_files")
				var p := String((files as PackedStringArray)[0])
				_check("картинка приложена: %s" % p.get_file(), FileAccess.file_exists(p))
				var attach: Variant = preview.get("chat_attach")
				_check("подпись вложений видна", attach != null and attach.visible)
				_check("ядру-заглушке ушёл запрос вставки", answered)
				_preview_text()
				_next(0.3)
			elif wait < -8.0:
				_check("картинка приложена", false)
				return _finish()
		2:
			if wait <= 0.0:
				var input: Variant = preview.get("chat_input")
				_check("текст вставлен в поле", input != null and str((input as TextEdit).text) == "тест")
				return _finish()
	return false


func _preview_text() -> void:
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "text", "text": "тест"})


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
