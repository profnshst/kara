extends SceneTree

# Проверка досылки слов для артикуляции (append в сообщении state).
#
# Зачем: с 1.7.21 голос играет потоком (первый звук за ~1 с), а слова для липсинка
# приходили в окно один раз, в начале фразы, и неполными — на длинных фразах губы
# двигались неточно. Ядро теперь досылает слова порциями:
#     {"type":"state","state":"talking","words":[…],"append":true}
# Порция обязана ДОПОЛНИТЬ текущую речь, а не перезапустить её: t по-прежнему
# секунды от начала аудио фразы, значит speech_t0 и word_cur трогать нельзя.
# Без поля append (или false) — прежний путь: заменить список и заякорить заново
# (так работают файловый путь и откаты).
#
# Первая часть проверок — прямые вызовы _arm_speech, вторая — те же сообщения
# через НАСТОЯЩИЙ протокол (свой WS-сервер на отдельном порту, живой мост
# владельца не трогаем).
#
# Запуск (оконный сценарий, как остальные):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_speech_append.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19880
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
	# Свой порт: не дёргаем живой мост владельца (иначе ядро шлёт свои состояния).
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


func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет открытого соединения для отправки state")
		return
	peer.send_text(JSON.stringify(payload))


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[speech] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[speech] FAIL %s" % label)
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


# --- состояние речи окна --------------------------------------------------

func _words() -> Array:
	return preview.get("speech_words")


func _word_list() -> Array:
	var out: Array = []
	for item: Dictionary in _words():
		out.append(str(item.get("w", "")))
	return out


func _times() -> Array:
	var out: Array = []
	for item: Dictionary in _words():
		out.append(float(item.get("t", 0.0)))
	return out


func _t0() -> int:
	return int(preview.get("speech_t0"))


func _total() -> float:
	return float(preview.get("speech_total"))


func _active() -> bool:
	return bool(preview.get("speech_active"))


func _cursor() -> int:
	return int(preview.get("word_cur"))


func _arm(words: Array, append: bool = false) -> void:
	preview._arm_speech(words, append)


func _run() -> void:
	await _frames(20)

	# --- 1. arm без append: замена и новое якорение (прежнее поведение) ------
	print("[speech] arm без append")
	_arm([{"t": 0.0, "d": 0.4, "w": "первое"}, {"t": 0.5, "d": 0.4, "w": "второе"}])
	await _frames(2)
	var t0_arm := _t0()
	_check("arm без append: первая порция встала целиком (%s)" % str(_word_list()), _word_list() == ["первое", "второе"])
	await _frames(2)
	_arm([{"t": 0.0, "d": 0.4, "w": "новое"}])
	await _frames(2)
	_check("arm без append: слова заменились (%s)" % str(_word_list()), _word_list() == ["новое"])
	_check("arm без append: таймлайн заякорен заново", _t0() != t0_arm)
	_check("arm без append: курсор сброшен, речь активна", _cursor() == 0 and _active())

	# --- 2. append дополняет текущую речь -----------------------------------
	print("[speech] append с новыми словами")
	_arm([{"t": 0.0, "d": 0.4, "w": "раз"}, {"t": 0.5, "d": 0.4, "w": "два"}])
	await _frames(2)
	var t0 := _t0()
	_arm([{"t": 1.0, "d": 0.4, "w": "три"}], true)
	await _frames(2)
	_check("append: список вырос до 3 (%s)" % str(_word_list()), _words().size() == 3)
	_check("append: старые слова не потеряны", _word_list() == ["раз", "два", "три"])
	_check("append: таймлайн НЕ переякорен (speech_t0 тот же)", _t0() == t0)
	_check("append: речь снова активна", _active())
	_check("append: speech_total по последнему слову (1.4), получено %.3f" % _total(), absf(_total() - 1.4) < 0.001)

	# --- 3. дубль по t не добавляется --------------------------------------
	print("[speech] append с дублем")
	var size_before := _words().size()
	_arm([{"t": 1.0, "d": 0.4, "w": "три"}, {"t": 1.5, "d": 0.3, "w": "четыре"}], true)
	await _frames(2)
	_check("append: дубль по t не добавился (было %d, стало %d)" % [size_before, _words().size()], _words().size() == size_before + 1)
	_check("append: новое слово из той же порции добавлено", _word_list().has("четыре"))
	_check("append: таймлайн по-прежнему тот же", _t0() == t0)
	_check("append: слова отсортированы по t (%s)" % str(_times()), _times() == [0.0, 0.5, 1.0, 1.5])

	# --- 4. append при пустом списке = обычный arm --------------------------
	print("[speech] append при пустом списке")
	preview.set("speech_words", [])
	preview.set("speech_active", false)
	preview.set("speech_total", 0.0)
	await _frames(2)
	var t0_empty := _t0()
	await _frames(2)
	_arm([{"t": 0.0, "d": 0.5, "w": "снова"}], true)
	await _frames(2)
	_check("append при пустом списке: слова появились (%s)" % str(_word_list()), _word_list() == ["снова"])
	_check("append при пустом списке: таймлайн заякорен (не с чем было дополнять)", _t0() != t0_empty and _active())

	# --- 5. мусорная порция не рвёт текущую речь ----------------------------
	print("[speech] append с мусором")
	var t0_garbage := _t0()
	var size_garbage := _words().size()
	_arm(["мусор", 42, null, {"t": "нет"}], true)
	await _frames(2)
	_check("append с мусорной порцией: речь не тронута (%s)" % str(_word_list()),
		_words().size() == size_garbage and _t0() == t0_garbage and _word_list() == ["снова"])

	# --- 6. прежний путь с мусором (регресс): речь гасится ------------------
	print("[speech] arm без append с мусором (регресс)")
	_arm(["мусор"])
	await _frames(2)
	_check("arm без append с мусором: речь погашена, слова пусты",
		_words().is_empty() and not _active() and absf(_total()) < 0.001)

	# --- 7. append не трогает курсор ----------------------------------------
	print("[speech] append и word_cur")
	_arm([{"t": 0.0, "d": 0.3, "w": "а"}, {"t": 0.4, "d": 0.3, "w": "б"}])
	await _frames(2)
	preview.set("word_cur", 1)
	var t0_cursor := _t0()
	_arm([{"t": 0.8, "d": 0.3, "w": "в"}], true)
	await _frames(2)
	_check("append: word_cur не сброшен и не ограничен (%d)" % _cursor(), _cursor() == 1 and _t0() == t0_cursor)

	# --- 8. порция в зазор, когда окно уже погасило речь ---------------------
	# Окно ставит speech_active = false через 0,3 с после конца слов; порция,
	# пришедшая в этот зазор, обязана дополнить список, а не начать заново.
	print("[speech] append в зазор после конца слов")
	_arm([{"t": 0.0, "d": 0.3, "w": "конец"}])
	await _frames(2)
	var t0_gap := _t0()
	preview.set("speech_active", false)
	_arm([{"t": 0.5, "d": 0.3, "w": "продолжение"}], true)
	await _frames(2)
	_check("append в зазор: список дополнен (%s)" % str(_word_list()), _word_list() == ["конец", "продолжение"])
	_check("append в зазор: таймлайн не переякорен", _t0() == t0_gap)
	_check("append в зазор: речь снова активна", _active())

	# --- 9. то же через настоящий протокол ----------------------------------
	print("[speech] через мост: state без append, затем append: true, затем false")
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600,
		20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not connected:
		_finish()
		return

	_send({
		"type": "state", "state": "talking", "text": "раз два",
		"words": [{"t": 0.0, "d": 0.4, "w": "раз"}, {"t": 0.5, "d": 0.4, "w": "два"}],
	})
	# Ждём именно этих слов: сравнивать по размеру нельзя — прежний список тоже
	# мог быть из двух слов, и проверка прошла бы до применения сообщения.
	var applied := await _wait_until(func() -> bool: return _word_list() == ["раз", "два"], 120, 3.0)
	var t0_msg := _t0()
	_check("через мост: state без append заменил слова целиком (%s)" % str(_word_list()), applied)

	_send({
		"type": "state", "state": "talking",
		"words": [{"t": 1.0, "d": 0.4, "w": "три"}], "append": true,
	})
	await _wait_until(func() -> bool: return _words().size() == 3, 120, 3.0)
	_check("через мост: append дополнил список (%s)" % str(_word_list()), _word_list() == ["раз", "два", "три"])
	_check("через мост: append не переякорил таймлайн", _t0() == t0_msg)

	_send({
		"type": "state", "state": "talking",
		"words": [{"t": 0.0, "d": 0.4, "w": "замена"}], "append": false,
	})
	await _wait_until(func() -> bool: return _word_list() == ["замена"], 120, 3.0)
	_check("через мост: append=false = прежний путь (замена)", _word_list() == ["замена"])
	_check("через мост: append=false заякорил таймлайн заново", _t0() != t0_msg)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[speech] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[speech] FAIL: %s" % f)
		quit(1)
		return
	print("[speech] OK")
	quit(0)
