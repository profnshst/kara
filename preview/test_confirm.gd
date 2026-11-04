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

	print("[confirm] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f in fails:
			print("[confirm] FAIL: %s" % f)
		quit(1)
		return
	print("[confirm] OK")
	quit(0)
