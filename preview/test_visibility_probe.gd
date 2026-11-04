extends SceneTree

# Фазы видимости для внешнего наблюдателя (проверка артефактов на экране).
# Запускать БЕЗ --headless. Синхронизация — файлами подтверждения:
# сцена печатает "READY <фаза>" и ждёт файл ack_<фаза> в KARA_E2E_ACK_DIR.
#
#   visible — Кара показана, область окна посчитана;
#   hidden  — Кара скрыта (окно прозрачное, мышь сквозь);
#   shown   — Кара снова показана.
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var ack_dir := ""
var started := false


func _initialize() -> void:
	ack_dir = OS.get_environment("KARA_E2E_ACK_DIR").strip_edges().replace("\\", "/")
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _process(_delta: float) -> bool:
	if started:
		return false
	started = true
	_run()
	return false


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _wait_ack(phase: String) -> void:
	var path := "%s/ack_%s" % [ack_dir, phase]
	var waited := 0.0
	while not FileAccess.file_exists(path) and waited < 20.0:
		await _frames(6)
		waited += 0.1


func _phase(phase: String) -> void:
	print("READY %s" % phase)
	await _wait_ack(phase)


func _run() -> void:
	# Фиксированная позиция: окно должно целиком попадать на экран, иначе съёмка
	# области захватывает край монитора и замер становится бессмысленным.
	DisplayServer.window_set_position(Vector2i(200, 100))
	await _frames(5)
	# Ждём модель и замер области окна.
	var waited := 0.0
	while preview.get("avatar") == null and waited < 12.0:
		await _frames(10)
		waited += 0.166
	await _frames(120)
	var region: Rect2 = preview._silhouette_rect()
	var win := Vector2(DisplayServer.window_get_size())
	var pos := DisplayServer.window_get_position()
	print("INFO window_pos=%d,%d size=%dx%d region=%.0f,%.0f,%.0fx%.0f content=%s" % [
		pos.x, pos.y, int(win.x), int(win.y),
		region.position.x, region.position.y, region.size.x, region.size.y,
		str(preview.get("content_rect"))])

	await _phase("visible")

	# Скрываем: область окна НЕ меняется, включается сквозной ввод.
	preview._set_win_visible(false)
	preview.set("win_alpha", 0.0)
	preview._apply_window_alpha()
	preview._apply_passthrough(false)
	await _frames(30)
	print("INFO hidden: region=%s click_through=%s" % [
		str(preview.get("passthrough_poly")), str(preview.get("click_through"))])
	await _phase("hidden")
	# Вторая съёмка скрытого состояния: отличает «застывший мусор» от шума фона.
	await _phase("hidden2")

	# Показываем снова: именно так это делает приложение (сначала win_visible,
	# иначе логика затухания в _process сразу вернёт alpha к нулю).
	preview._set_win_visible(true)
	preview.set("win_alpha", 1.0)
	preview._apply_window_alpha()
	preview._apply_passthrough(true)
	await _frames(30)
	print("INFO shown: click_through=%s" % str(preview.get("click_through")))
	await _phase("shown")

	print("PROBE done")
	quit()
