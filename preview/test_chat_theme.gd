extends SceneTree

# Тема окна диалога: тёмная по умолчанию, светлая по кнопке «Тема», выбор
# сохраняется. Проверки не требуют экрана: цвета стильбоксов и Theme —
# логические объекты, поэтому сцена запускается и в --headless.
#
# Сцена ГЕРМЕТИЧНА: мост настроен на свободный порт без слушателя — живой
# мост владельца (9876) не трогаем; settings_writes=false — user:// не пишем.
# Вывод дублируется в файл из KARA_THEME_TEST_LOG: stdout Godot под Windows
# буферизуется, и при зависании теряется.
#
# Запуск:
#   D:\Tools\Godot\godot.exe --headless --path F:\Кара --script res://preview/test_chat_theme.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19931
#: Сторож: столько кадров без завершения — считаем сцену зависшей.
const WATCHDOG_FRAMES := 1800

var preview: Variant = null
var fails: Array[String] = []
var checks := 0
var booted := false
var started := false
var finished := false
var frames := 0
var log_file: FileAccess = null


func _initialize() -> void:
	_boot()


func _log_line(line: String) -> void:
	print(line)
	if log_file != null:
		log_file.store_line(line)
		log_file.flush()


func _check(label: String, ok: bool) -> void:
	checks += 1
	var mark := "PASS" if ok else "FAIL"
	_log_line("[theme] %s %s" % [mark, label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	_log_line("[theme] FAIL %s" % label)
	fails.append(label)


func _finish() -> void:
	if finished:
		return
	finished = true
	_log_line("[theme] checks %d, fails %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			_log_line("[theme] FAIL: %s" % f)
		quit(1)
		return
	_log_line("[theme] OK")
	quit(0)


func _boot() -> void:
	if booted:
		return
	booted = true
	var log_path := OS.get_environment("KARA_THEME_TEST_LOG")
	if not log_path.is_empty():
		log_file = FileAccess.open(log_path, FileAccess.WRITE)
	_log_line("[theme] boot: script started, port %d" % PORT)
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", "e2e-token")
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		_fail("res://preview/preview.tscn not loaded")
		_finish()
		return
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)
	_log_line("[theme] boot: preview added, settings_writes=false")


func _process(_delta: float) -> bool:
	_boot()
	if finished:
		return true
	frames += 1
	if not started and preview != null:
		started = true
		_run()
	if frames > WATCHDOG_FRAMES:
		_fail("watchdog: no result after %d frames" % WATCHDOG_FRAMES)
		_finish()
	return false


func _run() -> void:
	for i in 10:
		await process_frame
	_log_line("[theme] run: preview ready")
	# Окно собираем сразу: тема применяется при сборке.
	preview.call("_chat_open", true)
	var dark_panel := Color(0.13, 0.14, 0.18)
	var light_panel := Color(0.94, 0.95, 0.97)
	var dark_text := Color(0.87, 0.89, 0.93)
	var light_text := Color(0.15, 0.17, 0.22)
	var sb: StyleBoxFlat = preview.get("chat_panel_sb")
	var chat: Window = preview.get("chat_win")
	_check("panel built", sb != null)
	_check("chat window built", chat != null)
	_check("default theme is dark", str(preview.get("chat_theme")) == "dark")
	_check("dark panel background", sb != null and sb.bg_color == dark_panel)
	var chat_log: RichTextLabel = preview.get("chat_log")
	_check("dark log text color",
		chat_log != null and chat_log.get_theme_color("default_color") == dark_text)
	_check("dark mode has no Theme resource", chat != null and chat.theme == null)
	var btn: Button = preview.get("chat_theme_btn")
	_check("theme button exists", btn != null and btn.text == "Тема")
	_check("tooltip names current theme", btn != null and str(btn.tooltip_text).contains("тёмная"))

	# --- светлая тема -------------------------------------------------------
	preview.call("_chat_theme_toggle")
	_log_line("[theme] run: toggled to light")
	_check("switched to light", str(preview.get("chat_theme")) == "light")
	_check("light panel background", sb.bg_color == light_panel)
	_check("light input background",
		(preview.get("chat_input_sb") as StyleBoxFlat).bg_color == Color(1.0, 1.0, 1.0))
	_check("light log text color", chat_log.get_theme_color("default_color") == light_text)
	_check("light mode attaches Theme", chat.theme != null)
	_check("tooltip names light theme", str(btn.tooltip_text).contains("светлая"))
	_check("light accent hex", preview.call("_chat_hex", "accent") == "2b5fb8")

	# --- обратно в тёмную ----------------------------------------------------
	preview.call("_chat_theme_toggle")
	_log_line("[theme] run: toggled back to dark")
	_check("switched back to dark", str(preview.get("chat_theme")) == "dark")
	_check("panel is dark again", sb.bg_color == dark_panel)
	_check("Theme detached again", chat.theme == null)
	_check("dark accent hex", preview.call("_chat_hex", "accent") == "7ab0ff")

	# Мусор в настройках не роняет: неизвестный ключ тихо даёт тёмную.
	preview.set("chat_theme", "ночь")
	_check("unknown theme falls back to dark",
		preview.call("_chat_hex", "muted") == "8b93a2" and str(preview.get("chat_theme")) == "dark")
	_finish()
