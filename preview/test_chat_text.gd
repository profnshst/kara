extends SceneTree

# Текст в окне чата: абзацы, разметка, контекстное меню, выделение и копирование.
#
# Жалобы владельца (14.11.2026): ответ приходит «сплошным полотном» (нет пустых
# строк между абзацами, списки и заголовки идут звёздочками), нет контекстного
# меню по правой кнопке, выделение мышью работает только снизу вверх.
#
# Сцена ГЕРМЕТИЧНА: свой WebSocket-сервер на своём порту, живой мост владельца
# (9876) не трогаем.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_text.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19889
const TOKEN := "e2e-token"

var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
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
	if peer != null:
		peer.poll()


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[text] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[text] FAIL %s" % label)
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


func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет соединения с тестовым мостом")
		return
	peer.send_text(JSON.stringify(payload))


func _log() -> RichTextLabel:
	return preview.get("chat_log")


func _raw() -> String:
	return str(preview.get("chat_log_raw"))


func _shown() -> String:
	var log := _log()
	return log.get_parsed_text() if log != null else ""


func _chat() -> Window:
	return preview.get("chat_win")


#: Показать ответ так, как это делает ядро (type=chat_show, обычный текст).
func _show(text: String) -> void:
	preview._chat_show({"type": "chat_show", "title": "Кара", "text": text})
	# Разметку отдаём кадру: append_text применяет BBCode сразу, но курсор и
	# выделение зависят от отрисовки.
	await _frames(3)


func _key(key: Key, ctrl: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	ev.ctrl_pressed = ctrl
	var chat := _chat()
	if chat != null:
		chat.push_input(ev)
	else:
		preview._chat_window_input(ev)


#: Протащить мышь по логу: обычное выделение, в любую сторону. Между событиями
#: пропускаем кадр — RichTextLabel обрабатывает нажатие, протяжку и отпускание
#: отдельными кадрами (иначе выделение не начинается вовсе).
func _drag(from: Vector2, to: Vector2) -> void:
	var chat := _chat()
	if chat == null:
		return
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = from
	chat.push_input(press, true)
	await _frames(2)
	var motion := InputEventMouseMotion.new()
	motion.position = to
	motion.relative = to - from
	motion.button_mask = MOUSE_BUTTON_MASK_LEFT
	chat.push_input(motion, true)
	await _frames(2)
	var up := InputEventMouseButton.new()
	up.button_index = MOUSE_BUTTON_LEFT
	up.pressed = false
	up.position = to
	chat.push_input(up, true)
	await _frames(2)


func _log_point(fx: float, fy: float) -> Vector2:
	var log := _log()
	return log.global_position + Vector2(log.size.x * fx, log.size.y * fy)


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
	preview._chat_open(false)
	await _frames(10)
	_check("окно чата открыто, лог на месте", _chat() != null and _log() != null)

	# --- 1. абзацы пустой строкой ------------------------------------------
	print("[text] --- 1: абзацы ---")
	await _show("Первый абзац ответа.\n\nВторой абзац ответа.")
	var raw := _raw()
	var shown := _shown()
	_check("абзацы разделены пустой строкой (сырой: %s)" % raw.substr(0, 40).replace("\n", "\\n"),
		raw.contains("Первый абзац ответа.\n\nВторой абзац ответа."))
	_check("в показанном тексте между абзацами пустая строка",
		shown.contains("Первый абзац ответа.\n\nВторой абзац ответа."))

	# --- 2. список построчно с отступом ------------------------------------
	print("[text] --- 2: список ---")
	await _show("Что я нашла:\n- первый пункт\n- второй пункт\n1. нумерованный")
	raw = _raw()
	shown = _shown()
	_check("список идёт с новой строки и отступом («%s»)" % shown.substr(shown.find("первый пункт") - 4, 16).replace("\n", "\\n"),
		shown.contains("  - первый пункт") and shown.contains("  - второй пункт"))
	_check("нумерованный пункт сохранён («1.»)", shown.contains("  1. нумерованный"))

	# --- 3. заголовок и выделения — BBCode, а не звёздочки ------------------
	print("[text] --- 3: заголовок и выделения ---")
	await _show("# Заголовок\n\nТут **жирный** и *курсив*, а вот `код`.")
	raw = _raw()
	shown = _shown()
	_check("заголовок показан BBCode-жирным (%s)" % ("[b][font_size=" in raw), raw.contains("[b][font_size="))
	_check("решётка заголовка в тексте не показывается", shown.contains("Заголовок") and not shown.contains("# Заголовок"))
	_check("звёздочек жирного в тексте нет", shown.contains("жирный") and not shown.contains("**"))
	_check("жирный размечен BBCode", raw.contains("[b]жирный[/b]"))
	_check("курсив размечен BBCode", raw.contains("[i]курсив[/i]"))
	_check("код — моноширинный тег", raw.contains("[code]код[/code]") and shown.contains("код"))

	# --- 4. экранирование: «[», «]», «&» ------------------------------------
	print("[text] --- 4: экранирование ---")
	var tricky := "Цена 5 & 7, тег [b]не жирный[/b] и ещё [url=x]ссылка[/url]."
	await _show(tricky)
	raw = _raw()
	shown = _shown()
	_check("«[» экранирована в сыром BBCode (литеральные скобки [lb]/[rb])",
		raw.contains("[lb]b[rb]") and raw.contains("[lb]url=x[rb]"))
	print("[text] отображено: «%s»" % shown.strip_edges().replace("\n", "\\n"))
	_check("исходный текст показывается буквально (без разметки)",
		shown.contains("тег [b]не жирный[/b]") and shown.contains("[url=x]ссылка[/url]"))
	_check("амперсанд показан как есть", shown.contains("5 & 7"))
	_check("жирного из текста не появилось (слово не стало жирным отдельно)",
		shown.contains("не жирный"))

	# --- 5. выделение мышью в ОБЕ стороны -----------------------------------
	print("[text] --- 5: выделение мышью ---")
	await _show("Строка один.\nСтрока два.\nСтрока три.\nСтрока четыре.\nСтрока пять.")
	var log := _log()
	await _drag(_log_point(0.05, 0.1), _log_point(0.9, 0.6))
	var down := log.get_selected_text()
	_check("выделение СВЕРХУ ВНИЗ работает («%s»)" % down.strip_edges().substr(0, 24).replace("\n", "\\n"), not down.is_empty())
	log.deselect()
	await _frames(2)
	await _drag(_log_point(0.9, 0.6), _log_point(0.05, 0.1))
	var up := log.get_selected_text()
	_check("выделение СНИЗУ ВВЕРХ работает («%s»)" % up.strip_edges().substr(0, 24).replace("\n", "\\n"), not up.is_empty())

	# --- 6. Ctrl+A / Ctrl+C -------------------------------------------------
	print("[text] --- 6: копирование ---")
	log.deselect()
	await _frames(2)
	DisplayServer.clipboard_set("")
	preview._chat_window_input(_ctrl_key(KEY_A))
	await _frames(3)
	var selected := log.get_selected_text()
	_check("Ctrl+A выделяет весь текст (%d символов)" % selected.length(), selected.contains("Строка один.") and selected.contains("Строка пять."))
	DisplayServer.clipboard_set("")
	preview._chat_window_input(_ctrl_key(KEY_C))
	await _frames(3)
	var clip := DisplayServer.clipboard_get()
	_check("Ctrl+C кладёт выделенное в буфер (%d символов)" % clip.length(), clip.contains("Строка один.") and clip.contains("Строка пять."))
	# Фокус в поле ввода — наши Ctrl+A/C не должны перехватываться.
	preview._chat_open(true)
	await _frames(3)
	var input: Variant = preview.get("chat_input")
	if input != null:
		(input as TextEdit).text = "мой текст"
		(input as TextEdit).grab_focus()
	await _frames(3)
	DisplayServer.clipboard_set("маркер")
	preview._chat_window_input(_ctrl_key(KEY_A))
	await _frames(2)
	_check("Ctrl+A в поле ввода не трогает лог (маркер в буфере цел)",
		DisplayServer.clipboard_get() == "маркер")

	# --- 7. контекстное меню ------------------------------------------------
	print("[text] --- 7: контекстное меню ---")
	var menu: Variant = preview.get("chat_menu")
	_check("меню создано", menu != null)
	if menu != null:
		var popup := menu as PopupMenu
		var labels: Array[String] = []
		for i in popup.item_count:
			if not popup.is_item_separator(i):
				labels.append(popup.get_item_text(i))
		_check("в меню есть «Копировать» и «Выделить всё» (%s)" % ", ".join(labels),
			labels.has("Копировать") and labels.has("Выделить всё"))
		# Правая кнопка по логу показывает меню.
		var chat := _chat()
		var right := InputEventMouseButton.new()
		right.button_index = MOUSE_BUTTON_RIGHT
		right.pressed = true
		right.position = _log_point(0.5, 0.5)
		if chat != null:
			chat.push_input(right)
		await _frames(3)
		_check("правая кнопка показывает меню", popup.visible)
		# Место меню: окно чата — отдельное окно, и его position экранный.
		# Раньше складывали только локальные координаты и меню уезжало в другой
		# конец монитора (жалоба владельца 14.11.2026) — проверяем, что оно внутри
		# прямоугольника окна чата, а не «где-то на экране».
		var cw: Variant = preview.get("chat_win")
		if cw != null:
			var cw_node := cw as Window
			var frame := Rect2i(Vector2i.ZERO, cw_node.size)
			if not cw_node.gui_embed_subwindows:
				frame = Rect2i(cw_node.position, cw_node.size)
			_check("меню открывается у курсора, внутри окна чата (меню %s, окно %s)" % [str(popup.position), str(frame)],
				frame.has_point(popup.position))
		popup.hide()
		# Пункты меню работают: «Выделить всё» → «Копировать».
		log.deselect()
		preview._chat_menu_pick(2)
		await _frames(3)
		DisplayServer.clipboard_set("")
		preview._chat_menu_pick(1)
		await _frames(3)
		_check("«Выделить всё» + «Копировать» кладут ответ в буфер",
			DisplayServer.clipboard_get().contains("Строка пять."))

	# --- 8. «Очистить окно» -------------------------------------------------
	preview._chat_menu_pick(3)
	await _frames(3)
	_check("«Очистить окно» очищает лог", _shown().strip_edges().is_empty() and _raw().is_empty())

	# --- 9. разметка в ОТВЕТЕ Кары (chat_assistant) -------------------------
	# Живая жалоба владельца 14.11.2026: в диалоговом окне ответ приходил
	# «сплошным полотном» — пустая строка между абзацами не сохранялась,
	# нумерованный список шёл обычным текстом. Причина: этот путь выводил текст
	# через _chat_esc, минуя конвертер разметки.
	print("[text] --- 9: разметка в ответе Кары ---")
	_send({"type": "chat_assistant", "text":
		"Вот что нашла: вчера было тихо.\n\nТеперь список:\n1. Первый пункт\n2. Второй пункт\n\nАбзац после списка."})
	await _frames(12)
	var ans_raw := _raw()
	var ans_shown := _shown()
	_check("ответ: пустая строка между абзацами сохранена",
		ans_raw.contains("Вот что нашла: вчера было тихо.\n\n"))
	_check("ответ: нумерация списка сохранена («%s»)" % ans_shown.substr(max(0, ans_shown.find("Первый пункт") - 6), 22).replace("\n", "\\n"),
		ans_shown.contains("1.") and ans_shown.contains("2.") and ans_shown.contains("Первый пункт"))
	_check("ответ: абзац после списка отделён пустой строкой",
		ans_shown.contains("\n\nАбзац после списка."))
	_check("ответ: пункты списка идут подряд, без пустых строк между ними",
		ans_shown.contains("1. Первый пункт\n2. Второй пункт")
		or ans_shown.contains("1. Первый пункт\n  2. Второй пункт"))
	# Различительная проверка: отступ у пункта списка ставит ТОЛЬКО конвертер
	# разметки (_chat_bbcode). Если ответ снова пойдёт через _chat_esc, отступа
	# не будет и эта проверка упадёт.
	_check("ответ: конвертер разметки применён (пункт списка с отступом)",
		ans_raw.contains("  1. Первый пункт"))

	# Модель иногда ставит ПУСТУЮ строку между пунктами списка. Список должен
	# остаться плотным, а не развалиться на отдельные абзацы.
	_send({"type": "chat_assistant", "text":
		"Вступление ко списку.\n\n1. Альфа\n\n2. Бета\n\nВывод после списка."})
	await _frames(12)
	var tight := _shown()
	_check("ответ: список плотный, даже если модель ставит пустые строки между пунктами («%s»)" % tight.substr(max(0, tight.find("Альфа") - 4), 30).replace("\n", "\\n"),
		tight.contains("1. Альфа\n  2. Бета") or tight.contains("1. Альфа\n2. Бета"))

	# --- 10. окно диалога помещается на экране целиком ----------------------
	if _chat() != null and DisplayServer.get_screen_count() > 0:
		var usable := DisplayServer.screen_get_usable_rect(DisplayServer.window_get_current_screen())
		var frame_all := Rect2i(_chat().position, _chat().size)
		_check("окно диалога целиком на экране (%s в %s)" % [str(frame_all), str(usable)],
			usable.encloses(frame_all))

	_finish()


func _ctrl_key(key: Key) -> InputEventKey:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	ev.ctrl_pressed = true
	return ev


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	server.stop()
	print("[text] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[text] FAIL: %s" % f)
		quit(1)
		return
	print("[text] OK")
	quit(0)
