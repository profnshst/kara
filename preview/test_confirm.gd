extends SceneTree

# Проверка панели подтверждения в окне чата.
#
# Владелец выбрал вариант «спрашивать перед записью файлов и отправкой форм»,
# поэтому подтверждение должно быть ВИДИМЫМ и требовать нажатия:
#  * панель появляется сама и открывает окно чата (вопрос, которого не видно, —
#    не подтверждение);
#  * «Разрешить»/«Отмена» отправляют ядру confirm_result с тем же id;
#  * без ответа панель снимается по таймауту, а не висит вечно.
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var fails: Array[String] = []
var checks := 0
var started := false
var sent: Array = []


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[confirm] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _process(_delta: float) -> bool:
	if started:
		return false
	started = true
	_run()
	return false


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _wait_until(pred: Callable, max_frames: int = 240, max_seconds: float = 5.0) -> bool:
	var t0 := Time.get_ticks_msec()
	for i in max_frames:
		if bool(pred.call()):
			return true
		await process_frame
		if float(Time.get_ticks_msec() - t0) / 1000.0 > max_seconds:
			break
	return bool(pred.call())


func _wait_armed() -> bool:
	# Кнопки подтверждения «взводятся» через CONFIRM_ARM_S: до этого нажатия
	# игнорируются, поэтому в проверках ждём взведения, а не жмём сразу.
	return await _wait_until(func() -> bool: return float(preview.get("confirm_arm_left")) <= 0.0)


func _on_send(payload: Dictionary) -> void:
	sent.append(payload)


func _request(text: String, id: String) -> void:
	preview._confirm_show({"type": "confirm_request", "id": id, "text": text, "kind": "file_write"})


func _run() -> void:
	await _frames(20)
	preview.set("confirm_send_callable", Callable(self, "_on_send"))
	preview._chat_open(false)
	await _frames(10)

	var panel: PanelContainer = preview.get("confirm_panel")
	var label: Label = preview.get("confirm_label")
	_check("панель подтверждения создана", panel != null and label != null)
	_check("панель скрыта, пока никто не спрашивал", panel != null and not panel.visible)

	# Вопрос приходит от ядра — панель появляется, окно чата открыто.
	var chat_win: Window = preview.get("chat_win")
	preview._chat_hide()
	await _frames(5)
	_request("Записать файл «отчёт.docx» в Documents\\Кара?", "id-1")
	await _frames(5)
	_check("панель показана с текстом вопроса", panel.visible and label.text.contains("отчёт.docx"))
	_check("окно чата открылось само", chat_win != null and chat_win.visible)
	_check("id запомнен", str(preview.get("confirm_id")) == "id-1")

	# «Взведение» кнопок: сразу после вопроса нажатия НЕ принимаются (0,3 с) —
	# так гасится клик, который «летел» в это место экрана, когда окно подняли.
	preview._confirm_answer(true)
	await _frames(3)
	_check("нажатие в первые 0,3 с проигнорировано (ответов %d, вопрос на экране)" % sent.size(),
		sent.is_empty() and panel.visible and str(preview.get("confirm_id")) == "id-1")
	var armed := await _wait_armed()
	_check("кнопки «взвелись» через 0,3 с (осталось %.2f с)" % float(preview.get("confirm_arm_left")), armed)

	# «Разрешить» → ядру уходит ok=true с тем же id, панель прячется.
	preview._confirm_answer(true)
	await _frames(5)
	_check("ответ отправлен (1 шт.)", sent.size() == 1)
	if sent.size() == 1:
		_check("тип ответа confirm_result", str(sent[0].get("type", "")) == "confirm_result")
		_check("id совпадает", str(sent[0].get("id", "")) == "id-1")
		_check("ok=true", bool(sent[0].get("ok", false)))
	_check("панель скрылась после ответа", not panel.visible)
	_check("id очищен", str(preview.get("confirm_id")) == "")

	# «Отмена» → ok=false.
	_request("Отправить форму на сайте?", "id-2")
	await _frames(5)
	await _wait_armed()
	preview._confirm_answer(false)
	await _frames(5)
	_check("отказ отправлен (2 шт.)", sent.size() == 2)
	if sent.size() == 2:
		_check("ok=false при отмене", not bool(sent[1].get("ok", true)))
		_check("id второго запроса", str(sent[1].get("id", "")) == "id-2")

	# Второй запрос подряд заменяет первый (старый id больше не действует).
	_request("Первый вопрос", "id-3")
	await _frames(3)
	_request("Второй вопрос", "id-4")
	await _frames(3)
	_check("новый вопрос заменил старый", label.text == "Второй вопрос" and str(preview.get("confirm_id")) == "id-4")

	# Таймаут: без ответа панель снимается сама.
	preview.set("confirm_deadline", Time.get_ticks_msec() / 1000.0 - 1.0)
	preview._confirm_tick()
	await _frames(3)
	_check("по таймауту панель снята", not panel.visible and str(preview.get("confirm_id")) == "")
	_check("ответ по таймауту не отправлялся", sent.size() == 2)

	# Пустой id — мусор от ядра: панель не показываем.
	_request("Без id", "")
	await _frames(3)
	_check("запрос без id игнорируется", not panel.visible)

	# --- диалог обязан появиться САМ в любом состоянии окна ----------------
	# Владелец (11.11.2026): «когда Кара запрашивает разрешение, диалоговое окно
	# должно открываться автоматически». Проверяем все случаи, что мы чинили:
	# окно спрятано автоскрытием, свёрнуто, в режиме «мышь насквозь», вопрос в
	# окне чата, а также что автопрятки нет, пока висит вопрос.
	print("[confirm] --- состояние окна: окно спрятано автоскрытием ---")
	preview._chat_hide()
	await _frames(5)
	preview.set("win_visible", false)
	preview.set("win_alpha", 0.0)
	preview._apply_window_alpha()
	preview._apply_passthrough(false)
	await _frames(3)
	_check("подготовка: окно спрятано и мышь проходит сквозь (visible=%s block=%s)"
		% [str(preview.get("win_visible")), str(preview.get("passthrough_block"))],
		not bool(preview.get("win_visible")) and not bool(preview.get("passthrough_block")))
	var pinned_before := bool(preview.get("pinned"))
	_request("Записать файл из спрятанного окна?", "id-5")
	await _frames(5)
	_check("спрятанное окно показалось", bool(preview.get("win_visible")))
	_check("альфа поднята до 1.0 (%.2f)" % float(preview.get("win_alpha")), float(preview.get("win_alpha")) > 0.99)
	_check("мышь снова ловится (passthrough выключен)", bool(preview.get("passthrough_block")))
	_check("форма окна — по силуэту, а не «сквозная» (%d точек)" % (preview.get("passthrough_poly") as PackedVector2Array).size(),
		(preview.get("passthrough_poly") as PackedVector2Array) == preview._region_poly())
	_check("панель подтверждения на экране", panel.visible)
	_check("окно чата показано и поверх", chat_win != null and chat_win.visible and bool(chat_win.always_on_top))

	# Пока висит вопрос, автоскрытие не срабатывает. Проверяем правило логикой:
	# «прогоняем» 8 секунд тиков автоскрытия и смотрим, что отсчёт не тикает и
	# окно не спряталось (иначе вопрос исчез бы вместе с окном).
	print("[confirm] --- автопрятки нет, пока висит вопрос ---")
	preview.set("autohide_wait", 0.05)
	var wait_before := float(preview.get("autohide_wait"))
	for tick in 8:
		preview._update_window_fade(1.0)
	_check("за 8 с тиков при висящем вопросе окно не спряталось", bool(preview.get("win_visible")) and panel.visible)
	_check("отсчёт автоскрытия не тикал (%.2f → %.2f)" % [wait_before, float(preview.get("autohide_wait"))],
		is_equal_approx(float(preview.get("autohide_wait")), wait_before))
	_check("вопрос всё ещё тот же", str(preview.get("confirm_id")) == "id-5")

	# Ответ возвращает обычный режим: панель скрыта, «пришпиленность» как была,
	# мышь снова проходит сквозь силуэт (иначе окно залипло бы навсегда).
	await _wait_armed()
	preview._confirm_answer(true)
	await _frames(10)
	_check("после ответа панель скрыта", not panel.visible)
	_check("флаг удержания снят", not bool(preview.get("confirm_hold")))
	_check("«пришпиленность» вернулась как была (было %s, стало %s)"
		% [str(pinned_before), str(preview.get("pinned"))], bool(preview.get("pinned")) == pinned_before)
	_check("форма снова по силуэту (%d точек)" % (preview.get("passthrough_poly") as PackedVector2Array).size(),
		(preview.get("passthrough_poly") as PackedVector2Array) == preview._region_poly())
	# …и автоскрытие снова работает: с коротким отсчётом окно уходит.
	preview.set("autohide_wait", 0.05)
	for tick in 6:
		preview._update_window_fade(0.5)
		await _frames(1)
	_check("после ответа автоскрытие снова срабатывает", not bool(preview.get("win_visible")))

	# Свёрнутое окно (Win+D, панель задач): вопрос обязан развернуть его.
	print("[confirm] --- окно свёрнуто ---")
	preview.set("win_visible", true)
	preview.set("win_alpha", 1.0)
	preview._apply_window_alpha()
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_MINIMIZED)
	await _frames(10)
	var was_min := bool(preview._os_window_minimized())
	_request("Отправить форму из свёрнутого окна?", "id-6")
	await _frames(10)
	_check("окно развёрнуто и показано (до запроса свёрнуто: %s)" % str(was_min),
		not bool(preview._os_window_minimized()) and bool(preview.get("win_visible")))
	_check("панель видна в развёрнутом окне", panel.visible)

	# Окно чата свёрнуто отдельно: вопрос обязан развернуть и ЕГО (кнопки
	# вопроса живут в окне чата — в свёрнутом окне они недостижимы), а фокус
	# встать на «Отмену»: случайный Enter тогда ничего не разрешает.
	print("[confirm] --- окно чата свёрнуто ---")
	var chat_min_before := false
	if DisplayServer.get_screen_count() > 0:
		DisplayServer.window_set_mode(chat_win.get_window_id(), DisplayServer.WINDOW_MODE_MINIMIZED)
		await _frames(5)
		chat_min_before = DisplayServer.window_get_mode(chat_win.get_window_id()) == DisplayServer.WINDOW_MODE_MINIMIZED
	_request("Отправить форму в свёрнутом чате?", "id-7")
	await _frames(10)
	var chat_min_now := false
	if DisplayServer.get_screen_count() > 0:
		chat_min_now = DisplayServer.window_get_mode(chat_win.get_window_id()) == DisplayServer.WINDOW_MODE_MINIMIZED
	_check("окно чата развёрнуто (до запроса свёрнуто: %s)" % str(chat_min_before),
		not chat_min_now and chat_win.visible)
	var no_btn: Button = preview.get("confirm_no_btn")
	_check("кнопка «Отмена» с фокусом (случайный Enter безопасен)", no_btn != null and no_btn.has_focus())

	# Таймаут: панель снимается, состояние не «залипает».
	print("[confirm] --- таймаут подтверждения ---")
	preview.set("confirm_deadline", Time.get_ticks_msec() / 1000.0 - 1.0)
	preview._confirm_tick()
	await _frames(10)
	_check("по таймауту панель снята и удержание снято", not panel.visible and not bool(preview.get("confirm_hold")))
	_check("по таймауту мышь снова сквозь силуэт",
		(preview.get("passthrough_poly") as PackedVector2Array) == preview._region_poly())

	print("[confirm] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f in fails:
			print("[confirm] FAIL: %s" % f)
		quit(1)
		return
	print("[confirm] OK")
	quit(0)
