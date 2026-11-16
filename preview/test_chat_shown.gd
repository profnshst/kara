extends SceneTree

# Показ окна чата: в видимой области, поверх других — и ЧЕСТНОЕ подтверждение.
#
# Жалоба владельца (14.11.2026): окно иногда появляется позади других или вне
# видимой области, а Кара при этом говорит «показала». Теперь на `chat_show`
# с полем `id` окно отвечает `{"type":"chat_shown","id":...,"ok":true,"rect":[...]}`
# ПОСЛЕ реальной отрисовки; если показать не вышло — ok:false. Без `id` —
# молчим (старый вызов).
#
# Сцена ГЕРМЕТИЧНА: свой WebSocket-сервер на своём порту; живой мост владельца
# (9876) не трогаем.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_shown.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19890
const TOKEN := "e2e-token"

var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
var shown: Array = []
var fails: Array[String] = []
var checks := 0
var booted := false
var started := false
var finished := false


func _initialize() -> void:
	_boot()


func _process(_delta: float) -> bool:
	_boot()
	if finished:
		return true
	_pump()
	if not started and preview != null:
		started = true
		_run()
	return false


func _boot() -> void:
	if booted:
		return
	booted = true
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", TOKEN)
	if server.listen(PORT, "127.0.0.1") != OK:
		_fail("не удалось занять порт %d" % PORT)
		_finish()
		return
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		_fail("res://preview/preview.tscn не загрузилась")
		_finish()
		return
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _pump() -> void:
	while server.is_connection_available():
		var conn := server.take_connection()
		if conn == null:
			continue
		peer = WebSocketPeer.new()
		if peer.accept_stream(conn) != OK:
			_fail("accept_stream не прошёл")
	if peer == null:
		return
	peer.poll()
	# Читаем то, что окно присылает ядру (в тесте ядро — мы).
	while peer.get_available_packet_count() > 0:
		var data := peer.get_packet().get_string_from_utf8()
		var json := JSON.new()
		if json.parse(data) != OK:
			continue
		var msg: Variant = json.data
		if msg is Dictionary and str((msg as Dictionary).get("type", "")) == "chat_shown":
			shown.append(msg)


func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет соединения с тестовым мостом")
		return
	peer.send_text(JSON.stringify(payload))


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[shown] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[shown] FAIL %s" % label)
	fails.append(label)


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _wait_until(pred: Callable, max_frames: int = 300, max_seconds: float = 6.0) -> bool:
	var t0 := Time.get_ticks_msec()
	for i in max_frames:
		if bool(pred.call()):
			return true
		await process_frame
		if float(Time.get_ticks_msec() - t0) / 1000.0 > max_seconds:
			break
	return bool(pred.call())


func _chat() -> Window:
	return preview.get("chat_win")


func _usable() -> Rect2i:
	var screens := DisplayServer.get_screen_count()
	if screens <= 0:
		return Rect2i()
	var screen := DisplayServer.window_get_current_screen()
	if screen < 0 or screen >= screens:
		screen = 0
	return DisplayServer.screen_get_usable_rect(screen)


func _run() -> void:
	await _frames(20)
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600, 20.0
	)
	_check("окно подключилось к своему мосту", connected)
	if not connected:
		_finish()
		return
	# Окно спрятано: показ должен его вернуть и подтвердить это.
	preview._chat_hide()
	await _frames(5)

	# --- 1. chat_show с id → chat_shown с тем же id и ok=true ---------------
	print("[shown] --- 1: подтверждение показа ---")
	_send({"type": "chat_show", "id": "show-1", "title": "Кара", "text": "Первая строка.\n\nВторой абзац."})
	var got := await _wait_until(func() -> bool: return shown.size() >= 1, 300, 6.0)
	_check("ядру ушло подтверждение показа", got and shown.size() == 1)
	if shown.size() >= 1:
		var m: Dictionary = shown[0]
		_check("id совпадает (%s)" % str(m.get("id", "")), str(m.get("id", "")) == "show-1")
		_check("ok=true", bool(m.get("ok", false)))
		_check("в ack есть focused/minimized (%s/%s)" % [str(m.get("focused")), str(m.get("minimized"))],
			m.has("focused") and m.has("minimized"))
		var rect: Variant = m.get("rect", [])
		_check("rect — четыре числа (%s)" % str(rect), rect is Array and (rect as Array).size() == 4)
		if rect is Array and (rect as Array).size() == 4:
			var w := int((rect as Array)[2])
			var h := int((rect as Array)[3])
			_check("размер окна в rect настоящий (%dx%d)" % [w, h], w > 0 and h > 0)
	_check("окно чата показано", _chat() != null and _chat().visible)
	_check("текст ответа реально в логе",
		(preview.get("chat_log") as RichTextLabel).get_parsed_text().contains("Второй абзац."))

	# --- 2. без id — молчим -------------------------------------------------
	print("[shown] --- 2: старый вызов без id ---")
	var before := shown.size()
	_send({"type": "chat_show", "title": "Кара", "text": "Без идентификатора."})
	await _frames(60)
	_check("без поля id подтверждения нет (%d → %d)" % [before, shown.size()], shown.size() == before)

	# --- 3. окно за пределами экрана → возвращается в видимую область ------
	print("[shown] --- 3: окно вынесено за экран ---")
	var chat := _chat()
	chat.position = Vector2i(-5000, -5000)
	await _frames(5)
	_send({"type": "chat_show", "id": "show-2", "title": "Кара", "text": "Верни меня на экран."})
	var got2 := await _wait_until(func() -> bool: return shown.size() >= 2, 300, 6.0)
	var bounds := _usable()
	var pos := chat.position
	_check("окно вернулось в видимую область (позиция %s, экран %s)" % [str(pos), str(bounds)],
		bounds.has_point(pos) or bounds.intersects(Rect2i(pos, chat.size)))
	_check("показ подтверждён вторым сообщением (ok=%s)" % (str(shown[1].get("ok")) if got2 and shown.size() >= 2 else "нет"),
		got2 and shown.size() >= 2 and bool(shown[1].get("ok", false)))
	if shown.size() >= 2:
		_check("id второго показа совпадает", str(shown[1].get("id", "")) == "show-2")
	_check("окно поверх остальных (always_on_top, без паузы меню)", bool(chat.always_on_top))

	# --- 4. пауза «поверх всех» уважается -----------------------------------
	print("[shown] --- 4: пауза верхнего слоя ---")
	preview.set("topmost_paused", true)
	_send({"type": "chat_show", "id": "show-3", "text": "Меню трея открыто."})
	await _wait_until(func() -> bool: return shown.size() >= 3, 300, 6.0)
	_check("при паузе меню окно не лезет поверх (always_on_top=false)", not bool(chat.always_on_top))
	preview.set("topmost_paused", false)
	await _frames(5)

	# --- 5. если показать не вышло — ok:false (не врём ядру) ---------------
	print("[shown] --- 5: честное ok=false ---")
	var before_neg := shown.size()
	preview._chat_hide()
	await _frames(5)
	preview._report_chat_shown("show-neg")
	var got_neg := await _wait_until(func() -> bool: return shown.size() > before_neg, 180, 4.0)
	_check("про скрытое окно пришло подтверждение", got_neg)
	if got_neg:
		var neg: Dictionary = shown[shown.size() - 1]
		_check("ok=false для скрытого окна (%s)" % str(neg.get("ok")), not bool(neg.get("ok", true)))
		_check("id негативного подтверждения свой", str(neg.get("id", "")) == "show-neg")

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	server.stop()
	print("[shown] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[shown] FAIL: %s" % f)
		quit(1)
		return
	print("[shown] OK")
	quit(0)
