extends SceneTree

# Проверка кнопок размера шрифта в окне чата («A−»/«A+»).
#
# Зачем: владелец просил минималистичные кнопки, которые уменьшают и увеличивают
# шрифт чата. Размер ОДИН на окно: лог, поле ввода и подписи вложений. Диапазон
# 11…20 pt, шаг 1, дефолт 15 — ровно тот вид, который у окна был до кнопок
# (лог и поле ввода 15 pt, подпись вложений 13, «Убрать» 12). Выбор сохраняется
# в user://settings.cfg (view/chat_font_size) и читается при старте.
#
# Сценарий трогает настоящий user://settings.cfg, поэтому файл владельца
# сохраняется до и возвращается после прогона, а на выходе запись запрещается.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_chat_font.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const USER_CFG := "user://settings.cfg"

var preview: Node
var fails: Array[String] = []
var checks := 0
var started := false
var backup_exists := false
var backup_text := ""


func _initialize() -> void:
	# Не трогаем живой мост владельца: уводим окно на свой порт, где никто не
	# слушает (сценарию нужен только интерфейс, а не ядро).
	OS.set_environment("KARA_BRIDGE_PORT", "19877")
	# Сохраняем настройки владельца и убираем файл, чтобы стартовать с дефолтов:
	# иначе чужой выбор размера сломает проверку «дефолт равен прежнему виду».
	_backup_user_settings()
	_remove_user_settings()
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)


func _process(_delta: float) -> bool:
	if started:
		return false
	started = true
	_run()
	return false


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[font] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _key(code: Key, ctrl: bool) -> InputEventKey:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.pressed = true
	ev.ctrl_pressed = ctrl
	return ev


func _backup_user_settings() -> void:
	var f := FileAccess.open(USER_CFG, FileAccess.READ)
	if f == null:
		backup_exists = false
		return
	backup_exists = true
	backup_text = f.get_as_text()
	f.close()


func _remove_user_settings() -> void:
	var dir := DirAccess.open("user://")
	if dir != null and dir.file_exists("settings.cfg"):
		dir.remove("settings.cfg")


func _restore_user_settings() -> void:
	if not backup_exists:
		_remove_user_settings()
		return
	var f := FileAccess.open(USER_CFG, FileAccess.WRITE)
	if f != null:
		f.store_string(backup_text)
		f.close()


func _user_cfg_font_size() -> Variant:
	var cfg := ConfigFile.new()
	if cfg.load(USER_CFG) != OK:
		return null
	return cfg.get_value("view", "chat_font_size", null)


func _source_text() -> String:
	var f := FileAccess.open("res://preview/preview.gd", FileAccess.READ)
	if f == null:
		return ""
	var text := f.get_as_text()
	f.close()
	return text


func _size_of(control: Control, font_name: String) -> int:
	if control == null:
		return -1
	return int(control.get_theme_font_size(font_name))


func _font_size() -> int:
	return int(preview.get("chat_font_size"))


func _run() -> void:
	await _frames(20)
	var consts: Dictionary = preview.get_script().get_script_constant_map()
	var fmin := int(consts.get("CHAT_FONT_MIN", 0))
	var fmax := int(consts.get("CHAT_FONT_MAX", 0))
	var fstep := int(consts.get("CHAT_FONT_STEP", 0))
	var fdef := int(consts.get("CHAT_FONT_DEFAULT", 0))
	_check(
		"диапазон и дефолт: %d..%d шаг %d дефолт %d" % [fmin, fmax, fstep, fdef],
		fmin == 11 and fmax == 20 and fstep == 1 and fdef == 15
	)

	preview._chat_open(false)
	await _frames(10)

	var minus: Button = preview.get("chat_font_minus")
	var plus: Button = preview.get("chat_font_plus")
	var log_node: RichTextLabel = preview.get("chat_log")
	var input_node: TextEdit = preview.get("chat_input")
	var attach_node: Label = preview.get("chat_attach")
	var attach_clear: Button = preview.get("chat_attach_clear")

	_check("кнопка A- создана", minus != null)
	_check("кнопка A+ создана", plus != null)
	if minus == null or plus == null:
		_finish()
		return
	_check("подписи кнопок A− и A+", minus.text == "A−" and plus.text == "A+")
	_check("кнопки видимы в окне чата", minus.is_visible_in_tree() and plus.is_visible_in_tree())
	_check("вид минималистичный (flat, без рамки)", minus.flat and plus.flat)
	_check("есть подсказки про Ctrl", not minus.tooltip_text.is_empty() and not plus.tooltip_text.is_empty())
	_check(
		"кнопки стоят рядом с полем ввода",
		minus.get_parent() != null and plus.get_parent() != null
		and minus.get_parent() == plus.get_parent()
		and minus.get_parent().get_parent() == input_node.get_parent()
	)

	# ВИД ПО УМОЛЧАНИЮ НЕ МЕНЯЕТСЯ: те же 15/15/13/12 pt, что были до кнопок.
	_check("при старте размер 15 pt (получено %d)" % _font_size(), _font_size() == 15)
	_check("лог чата 15 pt", _size_of(log_node, "normal_font_size") == 15)
	_check("жирный и курсив в логе тоже 15 pt",
		_size_of(log_node, "bold_font_size") == 15 and _size_of(log_node, "italics_font_size") == 15)
	_check("поле ввода 15 pt", _size_of(input_node, "font_size") == 15)
	_check("подпись вложений 13 pt (как было)", _size_of(attach_node, "font_size") == 13)
	_check("кнопка «Убрать» 12 pt (как было)", _size_of(attach_clear, "font_size") == 12)

	# Четыре нажатия A+ — ровно +4.
	for i in 4:
		plus.pressed.emit()
	await _frames(2)
	_check("после четырёх A+ шрифт 19 (получено %d)" % _font_size(), _font_size() == 19)
	_check("размер применился к логу", _size_of(log_node, "normal_font_size") == 19)
	_check("размер применился к полю ввода", _size_of(input_node, "font_size") == 19)
	_check("подписи вложений выросли вместе (17/16)",
		_size_of(attach_node, "font_size") == 17 and _size_of(attach_clear, "font_size") == 16)

	# Потолок 20: значение упирается и кнопка отключается.
	plus.pressed.emit()
	await _frames(2)
	_check("потолок 20 достигнут (получено %d)" % _font_size(), _font_size() == 20)
	_check("на потолке A+ отключена", plus.disabled)
	# Самая крупная строка всё ещё должна помещаться в окно (без обрезки кнопок).
	var input_row: Control = input_node.get_parent()
	var body: Control = input_row.get_parent()
	_check("при 20 pt строка ввода помещается в окно (%.0f <= %.0f)" % [input_row.size.x, body.size.x],
		body.size.x > 0.0 and input_row.size.x <= body.size.x + 1.0)
	plus.pressed.emit()
	await _frames(2)
	_check("на потолке значение не растёт", _font_size() == 20)

	# Пол 11: то же самое снизу.
	minus.pressed.emit()
	await _frames(2)
	_check("A- уменьшает до 19 (получено %d)" % _font_size(), _font_size() == 19)
	_check("после уменьшения A+ снова активна", not plus.disabled)
	for i in 12:
		minus.pressed.emit()
	await _frames(2)
	_check("пол 11 достигнут (получено %d)" % _font_size(), _font_size() == 11)
	_check("на полу A- отключена", minus.disabled)
	_check("на полу лог и поле ввода 11 pt",
		_size_of(log_node, "normal_font_size") == 11 and _size_of(input_node, "font_size") == 11)
	minus.pressed.emit()
	await _frames(2)
	_check("на полу значение не падает", _font_size() == 11)

	# Сохранение в user://settings.cfg и чтение при старте.
	var saved: Variant = _user_cfg_font_size()
	_check("значение сохранено в user://settings.cfg (%s)" % str(saved), saved is int and int(saved) == 11)
	preview._chat_font_nudge(3)
	await _frames(2)
	_check("после трёх шагов вверх 14 (получено %d)" % _font_size(), _font_size() == 14)
	saved = _user_cfg_font_size()
	_check("файл хранит 14 (%s)" % str(saved), saved is int and int(saved) == 14)
	preview.set("chat_font_size", 20)
	preview._load_settings()
	await _frames(2)
	_check("после повторной загрузки вернулось сохранённое 14 (получено %d)" % _font_size(), _font_size() == 14)
	_check("и применилось к логу", _size_of(log_node, "normal_font_size") == 14)

	# Горячие клавиши внутри окна чата.
	preview._chat_window_input(_key(KEY_EQUAL, true))
	await _frames(2)
	_check("Ctrl+= увеличивает до 15 (получено %d)" % _font_size(), _font_size() == 15)
	preview._chat_window_input(_key(KEY_MINUS, true))
	await _frames(2)
	_check("Ctrl+- уменьшает до 14 (получено %d)" % _font_size(), _font_size() == 14)
	preview._chat_window_input(_key(KEY_V, true))
	await _frames(2)
	_check("Ctrl+V шрифт не трогает (14)", _font_size() == 14)
	_check("вставка Ctrl+V в поле ввода на месте",
		_source_text().contains("KEY_V and (event as InputEventKey).ctrl_pressed"))

	# Ctrl+= в главном окне не должен менять бледность: раньше событие из окна
	# чата доходило до _unhandled_input и срабатывало дважды.
	var pale_before := float(preview.get("pale_mix"))
	preview._unhandled_input(_key(KEY_EQUAL, true))
	await _frames(2)
	_check("Ctrl+= не меняет бледность", is_equal_approx(float(preview.get("pale_mix")), pale_before))
	preview._unhandled_input(_key(KEY_EQUAL, false))
	await _frames(2)
	_check("обычный = по-прежнему меняет бледность",
		absf(float(preview.get("pale_mix")) - pale_before) > 0.001)

	_finish()


func _finish() -> void:
	# Настройки владельца возвращаем как было, писать больше не даём.
	preview.set("settings_writes", false)
	_restore_user_settings()
	print("[font] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f in fails:
			print("[font] FAIL: %s" % f)
		quit(1)
		return
	print("[font] OK")
	quit(0)
