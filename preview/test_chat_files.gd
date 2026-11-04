extends SceneTree

# Проверка кнопки «Добавить файл» в окне диалога.
#
# Зачем: файлы можно было только перетащить в окно, и о такой возможности никто
# не догадывался. Кнопка открывает системный диалог Windows (use_native_dialog),
# выбранные файлы идут в тот же список chat_files, что и перетаскивание.
#
# Запускать можно и с --headless: диалог не открывается, проверяется настройка.
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var fails: Array[String] = []
var checks := 0
var started := false


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _on_sent(payload: Dictionary, sink: Array) -> void:
	# Тестовый приёмник: сюда попадает то, что окно отправило бы в ядро.
	sink.append(payload)


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[files] %s %s" % ["PASS" if ok else "FAIL", label])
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


func _run() -> void:
	await _frames(20)
	preview._chat_open(false)
	await _frames(10)

	var btn: Button = preview.get("chat_file_btn")
	_check("кнопка «Добавить файл» создана", btn != null)
	if btn != null:
		_check("кнопка видима (текст: %s)" % btn.text, btn.visible and btn.text == "Добавить файл")
		_check("есть подсказка о лимите файлов", not btn.tooltip_text.is_empty())

	# Настройка диалога: ВСТРОЕННЫЙ (системный не отдавал files_selected —
	# файл выбирался, но до ядра не доходил), файловая система, несколько файлов.
	var dlg: FileDialog = preview._ensure_file_dialog()
	_check("диалог встроенный (use_native_dialog == false)", dlg != null and not dlg.use_native_dialog)
	if dlg != null:
		_check("доступ к файловой системе", dlg.access == FileDialog.ACCESS_FILESYSTEM)
		_check("можно выбрать несколько файлов", dlg.file_mode == FileDialog.FILE_MODE_OPEN_FILES)
		_check("фильтры заданы (%d)" % dlg.filters.size(), dlg.filters.size() >= 3)
		_check("фильтр «что Кара читает» на первом месте", dlg.filters.size() > 0 and dlg.filters[0].contains("docx") and dlg.filters[0].contains("pdf"))
	_check("повторный вызов возвращает тот же диалог", preview._ensure_file_dialog() == dlg)

	# Список файлов: добавление, дубликаты, лимит.
	preview._chat_files_dropped(PackedStringArray(["C:/tmp/a.docx", "C:/tmp/b.pdf"]))
	await _frames(2)
	var files: PackedStringArray = preview.get("chat_files")
	_check("файлы добавлены (%d)" % files.size(), files.size() == 2)
	# Строка вложений — ПОДПИСЬ, а не кнопка: раньше клик по ней молча стирал
	# список, и вложение выглядело «не дошедшим». Убирает отдельная кнопка.
	var attach_raw = preview.get("chat_attach")
	var attach: Label = attach_raw
	_check("строка вложений показывает имена", attach != null and attach.visible and attach.text.contains("a.docx") and attach.text.contains("b.pdf"))
	_check("строка вложений не кликабельна (подпись, а не кнопка)", not (attach_raw is Button))
	var clear_btn: Button = preview.get("chat_attach_clear")
	_check("есть отдельная кнопка «Убрать»", clear_btn != null and clear_btn.visible and clear_btn.text == "Убрать")

	preview._chat_files_dropped(PackedStringArray(["C:/tmp/a.docx"]))
	await _frames(2)
	files = preview.get("chat_files")
	_check("дубликат не добавлен (%d)" % files.size(), files.size() == 2)

	var many := PackedStringArray()
	for i in 20:
		many.append("C:/tmp/f%d.txt" % i)
	preview._chat_files_dropped(many)
	await _frames(2)
	files = preview.get("chat_files")
	# Константу скрипта читаем через карту констант: node.get() её не видит.
	var consts: Dictionary = preview.get_script().get_script_constant_map()
	var limit: int = int(consts.get("CHAT_MAX_FILES", 8))
	_check("лимит соблюдён (%d из %d)" % [files.size(), limit], files.size() == limit)

	# Очистка списка: по кнопке-строке вложений.
	preview._chat_clear_files()
	await _frames(2)
	files = preview.get("chat_files")
	_check("очистка убрала файлы", files.is_empty())
	_check("строка вложений скрылась", attach != null and not attach.visible)

	# ГЛАВНАЯ проверка: пути вложений действительно уходят в ядро вместе с текстом.
	# Раньше файл выбирался, но до Кары доходила только подпись (жалоба владельца).
	var sent: Array = []
	preview.set("chat_send_callable", Callable(self, "_on_sent").bind(sent))
	preview._chat_files_dropped(PackedStringArray(["C:/tmp/Ф18 ПРОТИВОВИРУСНЫЕ СРЕДСТВА.docx"]))
	preview.chat_input.text = "посмотри файл"
	preview._chat_send()
	await _frames(2)
	_check("сообщение отправлено через проверяемый канал (%d)" % sent.size(), sent.size() == 1)
	if sent.size() == 1:
		var payload: Dictionary = sent[0]
		var paths: Array = payload.get("files", [])
		_check("вложения ушли в сообщении (%d)" % paths.size(), paths.size() == 1)
		if paths.size() == 1:
			_check(
				"путь передан как есть («%s»)" % String(paths[0]),
				String(paths[0]) == "C:/tmp/Ф18 ПРОТИВОВИРУСНЫЕ СРЕДСТВА.docx"
			)
		_check("текст сообщения на месте", String(payload.get("text", "")) == "посмотри файл")
	preview.set("chat_send_callable", Callable())
	preview._chat_unlock()

	print("[files] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f in fails:
			print("[files] FAIL: %s" % f)
		quit(1)
		return
	print("[files] OK")
	quit(0)
