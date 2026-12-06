extends SceneTree
# Живая проверка окна разрешения: показать его на несколько секунд и выйти.
#
# Нужна потому, что headless-экран имеет размер 0×0 — центрирование там не
# проверить. Запуск (с экраном, не headless):
#   godot --path F:\Кара --script scripts/test_confirm_live.gd
# Затем снимок экрана: окно должно стоять по центру рабочей области.

var scene: Node
var frames := 0


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		print("LOAD FAILED preview")
		quit(1)
		return
	scene = packed.instantiate()
	root.add_child(scene)


func _process(_delta: float) -> bool:
	frames += 1
	if scene == null:
		return false
	if frames == 5:
		scene.ws.close()
		scene.reconnect_wait = 3600.0
		# Что происходит с ГЛАВНЫМ окном, когда показываем вопрос: в живом случае
		# 03.12.2026 оно оказалось свёрнутым, и дочернее окно ушло вместе с ним.
		print("ВСТРАИВАНИЕ подокон: %s" % ProjectSettings.get_setting(
			"display/window/subwindows/embed_subwindows"))
		print("ГЛАВНОЕ ОКНО до вопроса: режим=%d видимо=%s" % [
			DisplayServer.window_get_mode(), scene.win_visible])
		# Сворачиваем главное окно ПЕРЕД вопросом: именно так и было у владельца
		# (автоскрытие свернуло аватар, и вопрос пропал с экрана).
		DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_MINIMIZED)
		print("СВЕРНУЛ главное окно: режим=%d" % DisplayServer.window_get_mode())
		scene._confirm_show({
			"id": "live-check",
			"text": "Кара просит разрешение выполнить команду: Get-ChildItem -Path C:\\Users\\user\\Documents\\Кара\\отчёты -Recurse -Filter *.docx | Where-Object { $_.LastWriteTime -gt (Get-Date).AddDays(-30) } | Sort-Object LastWriteTime -Descending | Select-Object -First 20 | Export-Csv -Path C:\\Users\\user\\Documents\\Кара\\отчёты\\список.csv -Encoding UTF8 — записать этот файл в папку отчётов?"})
		var win: Control = scene.confirm_panel
		# Вопрос показывается ПОВЕРХ АВАТАРА, поэтому ориентируемся на экран
		# главного окна, а не на курсор (прежний _confirm_target_screen удалён).
		var screen_id: int = DisplayServer.window_get_current_screen()
		var area := DisplayServer.screen_get_usable_rect(screen_id)
		var want := Vector2(area.position) + Vector2(
			maxi((area.size.x - win.size.x) / 2, 0), maxi((area.size.y - win.size.y) / 2, 0))
		print("ЭКРАНОВ %d | курсор %s -> экран %d %s" % [
			DisplayServer.get_screen_count(), DisplayServer.mouse_get_position(), screen_id, area])
		print("ОКНО %s размером %s | ожидаемый центр %s | отклонение %.0f px | видно=%s" % [
			win.position, win.size, want, (win.position - want).length(), win.visible])
		print("ВЛЕЗАЕТ в экран: %s" % (
			win.position.x >= area.position.x and win.position.y >= area.position.y
			and win.position.x + win.size.x <= area.position.x + area.size.x
			and win.position.y + win.size.y <= area.position.y + area.size.y))
	if frames == 30:
		print("ПОСЛЕ вопроса: режим главного=%d | панель вопроса видна=%s" % [
			DisplayServer.window_get_mode(), scene.confirm_panel.visible])
	if frames == 30:
		print("ОКНО: главное id=%d | панель внутри холста: %s" % [
			scene.get_window().get_window_id(), scene.confirm_panel.get_parent().get_class()])
	if frames == 60:
		# Числа вместо глаз: видно ли текст целиком и не вылезают ли кнопки.
		var panel: Control = scene.confirm_panel
		var label: Label = scene.confirm_label
		print("ПАНЕЛЬ: поз=%s размер=%s видно=%s родитель=%s" % [
			panel.position, panel.size, panel.visible, panel.get_parent().get_class()])
		var sb: StyleBox = panel.get_theme_stylebox("panel")
		var alpha: float = -1.0
		if sb is StyleBoxFlat:
			alpha = sb.bg_color.a
		print("ФОН панели: непрозрачность=%s (1.0 — не просвечивает)" % alpha)
		print("ТЕКСТ: размер=%s нужно_по_тексту=%s" % [
			label.size, label.get_combined_minimum_size()])
		print("КНОПКИ: «%s» %s | «%s» %s" % [
			scene.confirm_ok_btn.text, scene.confirm_ok_btn.get_rect(),
			scene.confirm_no_btn.text, scene.confirm_no_btn.get_rect()])
		print("ОКНО аватара: размер=%s | панель внутри окна=%s" % [
			Vector2(scene.get_window().size), panel.get_global_rect()])
	if frames == 90:
		print("ГЛАВНОЕ ОКНО после вопроса: режим=%d видимо=%s | вопрос видно=%s" % [
			DisplayServer.window_get_mode(), scene.win_visible, scene.confirm_panel.visible])
		print("ПОЗИЦИЯ вопроса: %s | режим вопроса=%d" % [
			scene.confirm_panel.position, scene.confirm_panel.size])
	if frames >= 330:
		print("ЖИВАЯ ПРОВЕРКА ЗАВЕРШЕНА")
		quit(0)
		return true
	return false
