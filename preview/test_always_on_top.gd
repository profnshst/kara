extends SceneTree

# Проверка «окно Кары всегда поверх обычных окон» (жалоба владельца 09.11).
#
# Суть проблемы: Windows может ОСТАВИТЬ окну стиль WS_EX_TOPMOST (бит 0x8 в
# exstyle), но вынести его из верхней полосы Z-порядка — после показа/скрытия,
# смены формы окна (SetWindowRgn в passthrough), перерисовки со сдвигом и Win+D.
# Внешне это «Кара прячется за окна», хотя флаг «поверх всех» установлен.
# Возвращает окно наверх только свежий SetWindowPos(HWND_TOPMOST), а в Godot —
# повторная установка флага ALWAYS_ON_TOP (`_ensure_on_top` в preview.gd).
#
# Сцена проверяет, что после каждой такой операции флаг остаётся поднятым и что
# окно действительно возвращается в верхнюю полосу: шаги печатаются как
# `STEP n …`, а внешний наблюдатель (скрипт) в это время снимает Z-порядок через
# GetWindow(GW_HWNDNEXT) и сравнивает позицию окна Kara с чужими окнами.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_always_on_top.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const STEP_PAUSE_MS := 600

var preview: Variant = null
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
	if not started and preview != null:
		started = true
		_run()
	return false


func _boot() -> void:
	if booted:
		return
	booted = true
	# Свой порт: сцена не дёргает живой мост владельца.
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", "19881")
	OS.set_environment("KARA_BRIDGE_TOKEN", "e2e-token")
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		_fail("res://preview/preview.tscn не загрузилась")
		_finish()
		return
	preview = packed.instantiate()
	root.add_child(preview)
	# Настройки владельца сцена не пишет.
	preview.set("settings_writes", false)


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[ontop] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[ontop] FAIL %s" % label)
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


func _flag() -> bool:
	return DisplayServer.window_get_flag(DisplayServer.WINDOW_FLAG_ALWAYS_ON_TOP)


func _reasserts() -> int:
	return int(preview.get("topmost_reasserts"))


func _alpha() -> float:
	return float(preview.get("win_alpha"))


func _poly_size() -> int:
	var poly: Variant = preview.get("passthrough_poly")
	return (poly as PackedVector2Array).size() if poly is PackedVector2Array else -1


func _step(text: String) -> void:
	print("STEP %s" % text)
	await _frames(2)
	await _sleep_ms(STEP_PAUSE_MS)


func _sleep_ms(ms: int) -> void:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		await process_frame


func _run() -> void:
	await _frames(20)
	_check("флаг «поверх всех» стоит при старте", _flag())

	await _step("0 стартовое состояние")

	# --- passthrough: мышь сквозь и обратно ---------------------------------
	await _step("1 пасстхру: мышь сквозь")
	var before := _reasserts()
	preview._apply_passthrough(false)
	await _frames(2)
	_check("после «мышь сквозь» флаг всё ещё стоит", _flag())
	_check("окно переставлено наверх после смены формы (точек: %d)" % _poly_size(), _poly_size() == 3 and _reasserts() > before)

	await _step("2 пасстхру: снова ловим мышь")
	before = _reasserts()
	preview._apply_passthrough(true)
	await _frames(2)
	_check("после возврата «ловлю мышь» флаг стоит", _flag())
	_check("окно переставлено наверх (точек: %d)" % _poly_size(), _poly_size() == 4 and _reasserts() > before)

	# --- перерисовка со сдвигом (главный подозреваемый) ---------------------
	await _step("3 _force_repaint (сдвиг окна на пиксель)")
	before = _reasserts()
	preview._force_repaint()
	await _frames(2)
	_check("после перерисовки со сдвигом флаг стоит", _flag())
	_check("перерисовка тоже возвращает окно наверх", _reasserts() > before)

	# --- скрытие и возврат --------------------------------------------------
	await _step("4 скрытие (Кара гаснет)")
	preview._set_win_visible(false)
	var hidden := await _wait_until(func() -> bool: return _alpha() <= 0.001, 360, 8.0)
	_check("Кара скрыта (альфа %.2f)" % _alpha(), hidden)
	_check("в скрытом состоянии флаг не потерян", _flag())

	await _step("5 возврат (Кара снова на экране)")
	before = _reasserts()
	preview._set_win_visible(true)
	var shown := await _wait_until(func() -> bool: return _alpha() > 0.9, 360, 8.0)
	_check("Кара снова видна (альфа %.2f)" % _alpha(), shown)
	_check("после возврата флаг стоит", _flag())
	_check("возврат переставил окно наверх", _reasserts() > before)

	# --- сворачивание и разворот --------------------------------------------
	await _step("6 свернули окно и вернули")
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_MINIMIZED)
	await _frames(10)
	before = _reasserts()
	preview._restore_os_window()
	await _wait_until(func() -> bool: return DisplayServer.window_get_mode() == DisplayServer.WINDOW_MODE_WINDOWED, 240, 5.0)
	_check("окно развёрнуто", DisplayServer.window_get_mode() == DisplayServer.WINDOW_MODE_WINDOWED)
	_check("после разворота флаг стоит", _flag())
	_check("разворот переставил окно наверх", _reasserts() > before)

	# --- страховочный таймер ------------------------------------------------
	await _step("7 страховочная проверка по таймеру")
	before = _reasserts()
	preview.set("topmost_wait", 0.0)
	await _wait_until(func() -> bool: return _reasserts() > before, 180, 4.0)
	_check("страховка по таймеру подтверждает «поверх всех» (%d → %d)" % [before, _reasserts()], _reasserts() > before)
	_check("после страховки флаг стоит", _flag())

	# --- фокус в окне чата: не отбираем ------------------------------------
	await _step("8 чат с фокусом — окно не трогаем")
	preview._chat_open(true)
	await _frames(10)
	var chat: Variant = preview.get("chat_win")
	var chat_focused: bool = chat != null and bool(chat.visible) and DisplayServer.window_is_focused(chat.get_window_id())
	if chat_focused:
		before = _reasserts()
		preview._ensure_on_top()
		await _frames(2)
		_check("пока владелец печатает в чате, фокус не отбираем", _reasserts() == before)
	else:
		print("[ontop] примечание — окно чата не получило фокус, проверка паузы пропущена")
	preview._chat_hide()
	await _frames(4)
	before = _reasserts()
	preview._ensure_on_top()
	await _frames(2)
	_check("после закрытия чата окно снова подтверждает «поверх всех»", _reasserts() > before)

	# --- пауза «поверх всех» на время меню трея ----------------------------
	# Меню трея — обычное всплывающее окно Windows, и всегда-сверху аватар его
	# перекрывает. Ядро шлёт topmost_pause, пока меню открыто, и topmost_resume
	# после. На паузе сторож _ensure_on_top обязан молчать.
	await _step("9 пауза «поверх всех» — меню трея открыто")
	preview._chat_open(true)
	await _frames(10)
	chat = preview.get("chat_win")
	preview._handle_command({"command": "topmost_pause"})
	await _frames(2)
	_check("пауза включена", bool(preview.get("topmost_paused")))
	_check("пауза сняла флаг у главного окна", not _flag())
	_check("пауза сняла флаг у окна чата", chat != null and not bool(chat.always_on_top))
	before = _reasserts()
	# Три «тика» сторожа: подталкиваем таймер, но поднимать окно нельзя.
	preview.set("topmost_wait", 0.0)
	await _frames(40)
	_check("на паузе сторож не поднимает окно (%d → %d)" % [before, _reasserts()], _reasserts() == before)
	_check("на паузе флаг не вернулся", not _flag())
	_check("пауза не тронула видимость (альфа %.2f)" % _alpha(), _alpha() > 0.9)
	_check("пауза не тронула passthrough (точек: %d)" % _poly_size(), _poly_size() == 4)
	_check("пауза не тронула режим перетаскивания", not bool(preview.get("drag_mode")))
	preview._handle_command({"command": "topmost_resume"})
	await _frames(2)
	_check("возврат снял паузу", not bool(preview.get("topmost_paused")))
	_check("возврат вернул флаг главному окну", _flag())
	_check("возврат вернул флаг окну чата", chat != null and bool(chat.always_on_top))
	_check("возврат поднял окно наверх (%d → %d)" % [before, _reasserts()], _reasserts() > before)
	preview._chat_hide()
	await _frames(4)

	# --- ничего не сломали --------------------------------------------------
	await _step("10 пасстхру и перетаскивание не сломаны")
	_check("после возврата форма по силуэту (%d точек)" % _poly_size(), _poly_size() == 4)
	preview._set_drag_mode(true)
	await _frames(2)
	_check("режим перетаскивания включается и ловит мышь целиком (%d точек)" % _poly_size(), bool(preview.get("drag_mode")) and _poly_size() == 0)
	preview._set_drag_mode(false)
	await _frames(2)
	var poly_back := await _wait_until(func() -> bool: return _poly_size() == 4, 240, 5.0)
	_check("после перетаскивания форма снова по силуэту", poly_back)
	_check("флаг «поверх всех» в итоге стоит", _flag())

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	print("[ontop] переустановок «поверх всех» за прогон: %d" % _reasserts())
	print("[ontop] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[ontop] FAIL: %s" % f)
		quit(1)
		return
	print("[ontop] OK")
	quit(0)
