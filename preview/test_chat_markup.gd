extends SceneTree

# Разметка вызова инструмента в ответе и обрезка лога чата.
#
# 1. Модель иногда присылает вызов инструмента ОБЫЧНЫМ текстом — в окне его
#    показывать нельзя. Но окно обязано сохранить человеческий текст ответа:
#    раньше при малейшем подозрении на разметку возвращалось «Готово.» и ответ
#    терялся ЦЕЛИКОМ (ядро в такой ситуации вырезает только разметку,
#    core/speech.py::strip_tool_markup). Плюс проверки знали лишь ASCII-формы:
#    полноширинная «<｜tool▁calls｜>» (U+FF5C и U+2581) проходила как обычный текст.
# 2. Лог чата после переполнения должен держаться РОВНО на лимите: с прежним
#    «remove_paragraph(0, extra - 1)» в нём оставалась одна строка сверх лимита.
#
# Запуск (оконный сценарий, как остальные):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_markup.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19883
const TOKEN := "e2e-token"
#: Полноширинная форма вызова: «｜» U+FF5C и «▁» U+2581 вместо ASCII «|» и «_».
const FULLWIDTH_CALL := "<｜tool▁calls｜><｜tool▁name｜>read_file<｜/tool▁calls｜>"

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
	_pump_server()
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
		_fail("нет открытого соединения для отправки")
		return
	peer.send_text(JSON.stringify(payload))


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[markup] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[markup] FAIL %s" % label)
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


func _strip(text: String) -> String:
	return str(preview._chat_strip_markup(text))


func _raw_log() -> String:
	return str(preview.get("chat_log_raw"))


func _run() -> void:
	await _frames(20)
	preview._chat_open(false)
	await _frames(10)

	# --- 1. разметка вырезается, текст сохраняется ---------------------------
	print("[markup] --- разметка в ответе ---")
	var plain := "Привет! Сегодня 5 + 5 = 10."
	_check("без разметки текст не меняется", _strip(plain) == plain)
	_check("цифры без слов не превращаются в «Готово.»", _strip("5 + 5 = 10").contains("10"))

	var only_fullwidth := _strip(FULLWIDTH_CALL)
	_check("полноширинная разметка не показывается текстом (%s)" % only_fullwidth,
		only_fullwidth == "Готово." and not only_fullwidth.contains("tool"))
	_check("из полноширинной формы не остаётся имени инструмента", not only_fullwidth.contains("read_file"))

	var with_text := _strip("Сейчас посмотрю: " + FULLWIDTH_CALL)
	# Имя инструмента внутри тега остаётся текстом — ровно как в ядре
	# (core/speech.py::strip_tool_markup вырезает теги, содержимое не трогает).
	_check("текст вместе с разметкой сохраняется («%s»)" % with_text,
		with_text.contains("Сейчас посмотрю") and not with_text.contains("tool") and not with_text.contains("calls"))

	var ascii_tags := _strip("<tool_calls><tool_name>read_file</tool_name></tool_calls>")
	_check("ASCII-форма («<tool_calls>») тоже убирается (%s)" % ascii_tags, ascii_tags == "Готово.")

	var inline_invoke := _strip("Сейчас посмотрю: <invoke_name=\"read_file\">")
	_check("одноимённый тег внутри фразы вырезан, фраза осталась («%s»)" % inline_invoke,
		inline_invoke.contains("Сейчас посмотрю") and not inline_invoke.contains("invoke"))

	var antml := _strip("Сделаю: antml:invoke name=\"browser\"")
	_check("antml-форма вырезается, фраза осталась («%s»)" % antml, antml.contains("Сделаю") and not antml.contains("antml"))

	var dsml := _strip("<dsml_tool_calls>read_file</dsml_tool_calls>")
	_check("dsml-форма убирается (%s)" % dsml, dsml == "Готово.")

	var multiline := _strip("Первая строка.\n<｜tool▁calls｜><｜tool▁name｜>read_file<｜/tool▁calls｜>\nВторая строка.")
	_check("в многострочном ответе человеческие строки остаются",
		multiline.contains("Первая строка") and multiline.contains("Вторая строка") and not multiline.contains("tool"))

	var with_digits := _strip("Посчитала: <invoke name=\"calc\">5 + 5 = 10")
	_check("цифры рядом с разметкой сохраняются («%s»)" % with_digits, with_digits.contains("10") and with_digits.contains("Посчитала"))

	# --- 2. тот же путь через мост (chat_assistant) --------------------------
	print("[markup] --- через мост: chat_assistant ---")
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600,
		20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not connected:
		_finish()
		return

	_send({"type": "chat_assistant", "text": "Готово: " + FULLWIDTH_CALL, "voice": false})
	var got_text := await _wait_until(func() -> bool: return _raw_log().contains("Готово:"), 200, 5.0)
	_check("через мост: человеческий текст ответа доехал до лога", got_text)
	_check("через мост: полноширинная разметка в лог не попала",
		not _raw_log().contains("tool▁") and not _raw_log().contains("｜") and not _raw_log().contains("calls"))

	var before_len := _raw_log().length()
	_send({"type": "chat_assistant", "text": FULLWIDTH_CALL, "voice": false})
	await _wait_until(func() -> bool: return _raw_log().length() > before_len, 200, 5.0)
	var tail := _raw_log()
	_check("через мост: ответ из одной разметки показан как «Готово.»", tail.contains("Готово."))
	_check("через мост: в логе нет обрывков разметки",
		not tail.contains("tool▁") and not tail.contains("｜") and not tail.contains("invoke"))
	_check("через мост: кнопка чата разблокирована ответом", not bool(preview.get("chat_pending")))

	# --- 3. обрезка лога: ровно лимит ---------------------------------------
	print("[markup] --- обрезка лога ---")
	var consts: Dictionary = preview.get_script().get_script_constant_map()
	var limit := int(consts.get("CHAT_MAX_LINES", 400))
	var log_node: Variant = preview.get("chat_log")
	var log_before := int(log_node.get_paragraph_count())
	for i in 450:
		preview._chat_append("строка %d" % i)
	await _frames(4)
	var count_after := int(log_node.get_paragraph_count())
	_check("после 450 строк лог держится ровно на лимите (%d, лимит %d)" % [count_after, limit], count_after == limit)
	_check("лог не «застыл»: последняя строка на месте", _raw_log().contains("строка 449"))

	for i in 50:
		preview._chat_append("ещё %d" % i)
	await _frames(4)
	var count_more := int(log_node.get_paragraph_count())
	_check("после ещё 50 строк по-прежнему ровно лимит (%d)" % count_more, count_more == limit)
	_check("старые строки выброшены (прежних абзацев было %d, стало %d)" % [log_before, count_more], log_before <= limit and count_more == limit)
	var raw_max := int(consts.get("CHAT_RAW_MAX", 32768))
	_check("сырой хвост лога ограничен (%d <= %d)" % [_raw_log().length(), raw_max], _raw_log().length() <= raw_max)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[markup] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[markup] FAIL: %s" % f)
		quit(1)
		return
	print("[markup] OK")
	quit(0)
