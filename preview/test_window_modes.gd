extends SceneTree

# Проверка режимов окна Кары: «скрыть» / «показать» / «свернуть».
#
# Зачем: утром 08.11 визуализация «пропала» — окно оказалось СВЁРНУТЫМ
# (-32000,-32000, 190x32, IsIconic), при живом ядре и мосте. Причина: «скрытие»
# было только затуханием альфы, окно оставалось обычным окном в панели задач,
# его свернул Win+D — и вернуть было нечем. Плюс команда toggle (её шлют пункт
# трея и Ctrl+Alt+K) в диалоговом режиме вообще ничего не делала.
#
# Что проверяем здесь:
#  * hide гасит Кару и пускает мышь сквозь (и окно при этом НЕ свёрнуто);
#  * сворачивание (Win+D / панель задач) не оставляет окно «свёрнутым и
#    невидимым»: пока Кара скрыта — сворачивание снимается, пока показана —
#    приложение сообщает ядру minimized;
#  * show/toggle разворачивают свёрнутое окно (WINDOW_MODE_WINDOWED) и в
#    диалоговом, и в ручном режиме;
#  * скрытое окно продолжает принимать команды моста (иначе из него не вернуться);
#  * перетаскивание и область passthrough не сломаны.
#
# Сцена поднимает СВОЙ WebSocket-сервер на отдельном порту (живой мост владельца
# не трогаем) и читает сообщения visibility, которые окно присылает ядру.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_window_modes.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19878
const TOKEN := "e2e-token"

var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
var messages: Array = []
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
	# Сервер опрашивается каждый кадр — в том числе пока сценарий ждёт в await.
	_pump_server()
	if not started and preview != null:
		started = true
		_run()
	return false


func _boot() -> void:
	if booted:
		return
	booted = true
	# Свой порт: сцена не должна дёргать живой мост владельца.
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
	# Настройки владельца сцена не пишет.
	preview.set("settings_writes", false)


func _pump_server() -> void:
	while server.is_connection_available():
		var conn := server.take_connection()
		if conn == null:
			continue
		peer = WebSocketPeer.new()
		var err := peer.accept_stream(conn)
		if err != OK:
			_fail("accept_stream вернул код %d" % err)
	if peer != null:
		peer.poll()
		while peer.get_available_packet_count() > 0:
			var text := peer.get_packet().get_string_from_utf8()
			var msg: Variant = JSON.parse_string(text)
			if msg is Dictionary:
				messages.append(msg)


func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет открытого соединения для отправки %s" % str(payload.get("command", "")))
		return
	peer.send_text(JSON.stringify(payload))


func _cmd(name: String) -> void:
	_send({"type": "command", "command": name})


func _vis_states() -> Array:
	var out: Array = []
	for m: Dictionary in messages:
		if m.get("type") == "visibility":
			out.append(str(m.get("state", "")))
	return out


func _vis_count(state: String) -> int:
	var n := 0
	for s: String in _vis_states():
		if s == state:
			n += 1
	return n


func _last_vis() -> String:
	var states := _vis_states()
	return "" if states.is_empty() else str(states[states.size() - 1])


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[winmode] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[winmode] FAIL %s" % label)
	fails.append(label)


func _minimized() -> bool:
	return DisplayServer.window_get_mode() == DisplayServer.WINDOW_MODE_MINIMIZED


func _mode_name() -> String:
	match DisplayServer.window_get_mode():
		DisplayServer.WINDOW_MODE_WINDOWED:
			return "WINDOWED"
		DisplayServer.WINDOW_MODE_MINIMIZED:
			return "MINIMIZED"
		DisplayServer.WINDOW_MODE_MAXIMIZED:
			return "MAXIMIZED"
		DisplayServer.WINDOW_MODE_FULLSCREEN:
			return "FULLSCREEN"
		_:
			return "OTHER"


func _alpha() -> float:
	return float(preview.get("win_alpha"))


func _app_hidden() -> bool:
	# «Скрыто» = Кара погашена (альфа 0) и мышь сквозь. Главное окно Godot
	# спрятать нельзя, поэтому скрытие — это именно погашенное окно.
	return _alpha() <= 0.001


func _app_shown() -> bool:
	return _alpha() > 0.9 and bool(preview.get("win_visible")) and not _minimized()


func _poly_size() -> int:
	var poly: Variant = preview.get("passthrough_poly")
	return (poly as PackedVector2Array).size() if poly is PackedVector2Array else -1


func _wait_until(pred: Callable, max_frames: int = 300, max_seconds: float = 6.0) -> bool:
	var t0 := Time.get_ticks_msec()
	for i in max_frames:
		if bool(pred.call()):
			return true
		await process_frame
		if float(Time.get_ticks_msec() - t0) / 1000.0 > max_seconds:
			break
	return bool(pred.call())


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _run() -> void:
	# Ждём подключения окна к нашему серверу.
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600,
		20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not connected:
		_finish()
		return
	await _frames(10)

	# --- стартовое состояние -------------------------------------------------
	print("[winmode] шаг 1: стартовое состояние")
	_check("при старте Кара на экране", _app_shown())
	_check("окно отчиталось ядру состоянием shown", _vis_count("shown") >= 1)

	# --- hide: Кара гаснет, окно не сворачивается ----------------------------
	print("[winmode] шаг 2: hide")
	_cmd("hide")
	var hidden := await _wait_until(func() -> bool: return _app_hidden(), 360, 8.0)
	_check("после hide Кара погашена (альфа %.2f)" % _alpha(), hidden)
	_check("скрытое окно НЕ свёрнуто (скрыть и свернуть — разные состояния, режим %s)" % _mode_name(), not _minimized())
	_check("ядру сообщено hidden", _vis_count("hidden") >= 1)
	_check("форма окна ушла за пределы окна (мышь сквозь, точек: %d)" % _poly_size(), _poly_size() == 3)

	# --- сворачивание скрытого окна снимается --------------------------------
	# Это и есть утренний случай: свёрнутое и невидимое окно вернуть было нечем.
	print("[winmode] шаг 3: скрытое окно свернули снаружи")
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_MINIMIZED)
	await _frames(10)
	var unstuck := await _wait_until(func() -> bool: return not _minimized(), 240, 5.0)
	_check("сворачивание скрытого окна снимается (режим %s) — окно не остаётся свёрнутым и невидимым" % _mode_name(), unstuck)
	_check("состояние осталось hidden (это не «свёрнуто»)", _last_vis() == "hidden")
	_check("Кара всё ещё скрыта, а не выскочила на экран", _app_hidden())

	# --- toggle из скрытого: путь трея и Ctrl+Alt+K --------------------------
	print("[winmode] шаг 4: toggle из скрытого")
	var shown_before := _vis_count("shown")
	_cmd("toggle")
	var back := await _wait_until(func() -> bool: return _app_shown(), 360, 8.0)
	_check("скрытое окно принимает команды моста (toggle вернул Кару)", back)
	_check("после toggle Кара на экране и окно не свёрнуто (режим %s)" % _mode_name(), _app_shown())
	_check("ядру сообщено shown повторно (было %d, стало %d)" % [shown_before, _vis_count("shown")],
		_vis_count("shown") > shown_before)

	# --- сворачивание показанного окна видно ядру ----------------------------
	print("[winmode] шаг 5: показанное окно свернули снаружи (Win+D / панель задач)")
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_MINIMIZED)
	var noticed := await _wait_until(func() -> bool: return _vis_count("minimized") >= 1, 300, 6.0)
	_check("окно свёрнуто (режим %s)" % _mode_name(), _minimized())
	_check("приложение заметило сворачивание и сообщило ядру minimized", noticed)
	_check("последнее состояние — minimized", _last_vis() == "minimized")

	# --- show разворачивает свёрнутое ---------------------------------------
	print("[winmode] шаг 6: show разворачивает свёрнутое")
	_cmd("show")
	var restored := await _wait_until(func() -> bool: return not _minimized(), 300, 6.0)
	_check("show разворачивает свёрнутое окно (режим %s)" % _mode_name(), restored)
	var visible := await _wait_until(func() -> bool: return _app_shown(), 360, 8.0)
	_check("и Кара снова на экране", visible)
	_check("последнее состояние — shown", _last_vis() == "shown")

	# --- toggle из показанного в диалоговом режиме (то, что было мёртвым) ----
	print("[winmode] шаг 7: toggle из показанного (диалоговый режим)")
	_cmd("toggle")
	var hidden_again := await _wait_until(func() -> bool: return _app_hidden(), 360, 8.0)
	_check("toggle из показанного скрывает Кару (диалоговый режим), режим %s" % _mode_name(), hidden_again)
	_check("при этом окно не свёрнуто", not _minimized())
	_check("последнее состояние — hidden", _last_vis() == "hidden")

	# --- ручной режим: toggle обязан работать и там --------------------------
	print("[winmode] шаг 8: ручной режим")
	preview.set_ui_mode("manual")
	var manual_shown := await _wait_until(func() -> bool: return _app_shown(), 360, 8.0)
	_check("в ручном режиме Кара показана", manual_shown and str(preview.get("ui_mode")) == "manual")
	_cmd("toggle")
	var manual_hidden := await _wait_until(func() -> bool: return _app_hidden(), 360, 8.0)
	_check("toggle в ручном режиме скрывает", manual_hidden)
	_cmd("toggle")
	var manual_back := await _wait_until(func() -> bool: return _app_shown(), 360, 8.0)
	_check("и возвращает Кару обратно (режим %s)" % _mode_name(), manual_back)

	# --- перетаскивание и passthrough не сломаны -----------------------------
	print("[winmode] шаг 9: Ctrl+Alt+тащить и passthrough")
	_send({"type": "command", "command": "drag", "on": true})
	var dragging := await _wait_until(func() -> bool: return bool(preview.get("drag_mode")), 180, 4.0)
	_check("режим перетаскивания включается", dragging)
	_check("в перетаскивании окно ловит мышь целиком (точек: %d)" % _poly_size(), _poly_size() == 0)
	_send({"type": "command", "command": "drag", "on": false})
	var drag_off := await _wait_until(func() -> bool: return not bool(preview.get("drag_mode")), 180, 4.0)
	_check("режим перетаскивания выключается", drag_off)
	var poly_back := await _wait_until(func() -> bool: return _poly_size() == 4, 300, 6.0)
	_check("после перетаскивания область снова по силуэту (точек: %d)" % _poly_size(), poly_back)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[winmode] состояния visibility: %s" % str(_vis_states()))
	print("[winmode] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[winmode] FAIL: %s" % f)
		quit(1)
		return
	print("[winmode] OK")
	quit(0)
