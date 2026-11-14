extends SceneTree

# E2E-проверка показа блока chat_show в окне Кары.
#
# Сцена поднимает собственный WebSocket-сервер на отдельном порту (ядро в
# hotkey-режиме не запускаем — оно перехватывает клавиатуру), инстанцирует
# res://preview/preview.tscn и шлёт настоящие кадры протокола: реальный
# https-адрес, битые адреса, опасные схемы и битые типы полей. Проверяются:
# самостоятельное открытие окна без перехвата фокуса, always_on_top, разметка
# [url=…], отказ от опасных схем в meta_clicked, устойчивость к мусору.
#
# Запуск:
#   D:\Tools\Godot\godot.exe --headless --path F:\Кара --script preview/test_panel_e2e.gd
# Код возврата: 0 — все проверки прошли, 1 — есть падения.

const PORT := 19876
const TOKEN := "e2e-token"
const MAX_FRAMES := 1200

var failures: Array[String] = []
var notes: Array[String] = []
var opened: Array[String] = []
var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
var booted := false
var finished := false
var frame := 0
var step := 0
var step_frame := 0

func _initialize() -> void:
	_boot()

func _process(_delta: float) -> bool:
	_boot()
	if finished:
		return true
	frame += 1
	step_frame += 1
	if frame > MAX_FRAMES:
		_fail("таймаут: шаг %d не завершился за %d кадров" % [step, MAX_FRAMES])
		_finish()
		return true
	_pump_server()
	if not finished:
		_run_step()
	return finished

func _boot() -> void:
	if booted:
		return
	booted = true
	# Preview читает хост/порт/токен из окружения в _ready — подменяем заранее.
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
	# Тестовый шов: настоящий браузер в тесте не запускаем.
	preview.shell_open_callable = func(u: String) -> void: opened.append(u)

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

func _run_step() -> void:
	match step:
		0:
			# Ждём, пока окно само подключится к нашему серверу.
			if peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online):
				_send_chat_show_full()
				_next()
		1:
			if _waited(10):
				_check_full_block()
				_send_chat_show_empty()
				_next()
		2:
			if _waited(10):
				_check_empty_and_broken_types()
				_check_meta_clicked()
				_check_contract()
				_finish()

func _waited(frames: int) -> bool:
	return step_frame >= frames

func _next() -> void:
	step += 1
	step_frame = 0

func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет открытого соединения для отправки")
		return
	peer.send_text(JSON.stringify(payload))

func _send_chat_show_full() -> void:
	_send({
		"type": "chat_show",
		"title": "Заголовок [тест]",
		"text": "Текст со скобками [b] и переносом\nвторая строка",
		"links": [
			{"url": "https://example.com/page?a=1&b=2", "title": "Пример"},
			{"url": "file:///C:/secret.txt", "title": "файл"},
			{"url": "not a url", "title": "битая"},
			{"url": "javascript:alert(1)", "title": "js"},
			{"url": 42, "title": "число"},
			{"url": "https://example.org/без-подписи", "title": ""},
		],
		"note": "ссылки не подтверждены источниками",
	})

func _send_chat_show_empty() -> void:
	# Минимум полей: окно просто открывается, без ошибок и без мусора в логе.
	_send({"type": "chat_show"})
	_send({"type": "chat_show", "title": "", "text": "", "links": "битая строка", "note": null})

func _check_full_block() -> void:
	var win: Variant = preview.chat_win
	_expect(win != null, "chat_win не создан")
	if win == null:
		return
	_expect(bool(win.visible), "окно диалога не открылось само")
	# В headless подокон нет: окно встраивается, и флаг always_on_top движок не
	# хранит. Тогда установку флага проверяем по исходнику preview.gd.
	if DisplayServer.has_feature(DisplayServer.FEATURE_SUBWINDOWS):
		_expect(bool(win.always_on_top), "chat_win.always_on_top не выставлен")
	else:
		notes.append("headless без подокон: always_on_top проверен по исходнику")
		_expect(_source_has("chat_win.always_on_top = not topmost_paused"), "в исходнике нет установки chat_win.always_on_top")
		_expect(_source_has("chat_win.move_to_foreground()"), "в исходнике нет chat_win.move_to_foreground()")
	var body := _log_text()
	_expect(body.contains("[url=https://example.com/page?a=1&b=2]Пример[/url]"), "нет кликабельной ссылки с подписью")
	_expect(body.contains("[url=https://example.org/без-подписи]https://example.org/без-подписи[/url]"), "подпись по умолчанию не равна адресу")
	_expect(body.contains("Заголовок [lb]тест[rb]"), "заголовок со скобками не экранирован")
	_expect(body.contains("Текст со скобками [lb]b[rb]"), "текст со скобками не экранирован")
	_expect(body.contains("файл (file:///C:/secret.txt)"), "битый file-адрес не показан обычным текстом")
	_expect(body.contains("битая (not a url)"), "битый адрес не показан обычным текстом")
	_expect(body.contains("js (javascript:alert(1))"), "javascript-ссылка не показана обычным текстом")
	_expect(not body.contains("[url=file://"), "file:// обёрнут в тег url")
	_expect(not body.contains("[url=javascript"), "javascript: обёрнут в тег url")
	_expect(not body.contains("[url=not"), "невалидный адрес обёрнут в тег url")
	_expect(not body.contains("число"), "элемент с числовым url не пропущен")
	_expect(body.contains("ссылки не подтверждены источниками"), "пометка note не показана")

func _check_empty_and_broken_types() -> void:
	var win: Variant = preview.chat_win
	_expect(win != null and bool(win.visible), "окно закрылось после пустого chat_show")
	var body := _log_text()
	_expect(not body.contains("<null>"), "null-поле попало в лог как <null>")
	_expect(not body.contains("битая строка"), "строка вместо массива links попала в лог")

func _check_meta_clicked() -> void:
	# Кликаем через настоящий сигнал: так проверяется и подключение meta_clicked.
	preview.chat_log.meta_clicked.emit("HTTPS://Example.COM/Path?q=1")
	_expect(opened.size() == 1, "https-ссылка не открыта (opened=%s)" % str(opened))
	if opened.size() == 1:
		_expect(opened[0] == "HTTPS://Example.COM/Path?q=1", "открыт не тот адрес: " + opened[0])
	for bad: String in ["file:///C:/Windows/win.ini", "javascript:alert(1)", "data:text/html,x", "mailto:a@b.c", "ftp://host/x"]:
		preview.chat_log.meta_clicked.emit(bad)
	preview.chat_log.meta_clicked.emit(42)
	_expect(opened.size() == 1, "опасная схема была открыта: %s" % str(opened))
	_expect(_log_text().contains("Ссылка не открыта"), "нет предупреждения в логе об отклонённой ссылке")

func _check_contract() -> void:
	var log_node: Variant = preview.chat_log
	_expect(log_node != null, "chat_log не создан")
	if log_node == null:
		return
	_expect(bool(log_node.meta_underlined), "meta_underlined выключен")
	_expect(log_node.meta_clicked.get_connections().size() > 0, "meta_clicked ни к чему не подключён")
	# В обычной работе (без тестового шва) адрес уходит в системный браузер.
	_expect(_source_has("OS.shell_open(url)"), "в исходнике нет OS.shell_open(url)")

func _log_text() -> String:
	if preview == null:
		return ""
	# chat_log.text не хранит append_text, поэтому читаем сохранённый хвост BBCode.
	return str(preview.chat_log_raw)

func _source_has(needle: String) -> bool:
	var f := FileAccess.open("res://preview/preview.gd", FileAccess.READ)
	if f == null:
		return false
	var src := f.get_as_text()
	f.close()
	return src.contains(needle)

func _expect(ok: bool, message: String) -> void:
	if not ok:
		failures.append(message)

func _fail(message: String) -> void:
	failures.append(message)

func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	if failures.is_empty():
		for n: String in notes:
			print("TEST_PANEL_E2E: примечание — " + n)
		print("TEST_PANEL_E2E: OK — окно открывается само, ссылки кликабельны, опасные схемы отклонены")
		quit(0)
	else:
		for f: String in failures:
			print("TEST_PANEL_E2E: FAIL — " + f)
		print("TEST_PANEL_E2E: лог окна:\n" + _log_text())
		quit(1)
