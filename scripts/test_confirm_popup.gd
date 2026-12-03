extends SceneTree
# Проверка: вопрос о разрешении появляется в ОТДЕЛЬНОМ окне по центру экрана.
#
# Жалоба владельца 03.12.2026: вопрос показывался в окне чата, а оно в этот
# момент не поднималось — запрос не был виден. Здесь проверяем машинно:
#   1) всплывающее окно становится видимым;
#   2) его центр совпадает с центром рабочей области экрана;
#   3) окно чата при этом НЕ открывается;
#   4) текст вопроса и обе кнопки на месте.
#
# Запуск: godot --headless --path F:\Кара --script scripts/test_confirm_popup.gd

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
	if frames == 3:
		scene.ws.close()
		scene.reconnect_wait = 3600.0
		scene._confirm_show({"id": "probe-1", "text": "Разрешить записать файл отчёт.docx?"})
		return false
	if frames == 5:
		var win: Window = scene.confirm_win
		var problems := 0
		if win == null:
			print("ПРОВАЛ: всплывающего окна нет вовсе")
			return true
		print("окно видно: %s" % win.visible)
		if not win.visible:
			problems += 1
		var area := DisplayServer.screen_get_usable_rect(DisplayServer.window_get_current_screen())
		var want := area.position + Vector2i(
			maxi((area.size.x - win.size.x) / 2, 0), maxi((area.size.y - win.size.y) / 2, 0)
		)
		var off := (win.position - want).length()
		print("экран %s | ожидаемый центр %s | окно %s | отклонение %.0f px" % [
			area, want, win.position, off])
		if off > 4.0:
			problems += 1
		var chat_open: bool = scene.chat_win != null and scene.chat_win.visible
		print("окно чата открыто: %s (не должно)" % chat_open)
		if chat_open:
			problems += 1
		print("текст вопроса: %s" % scene.confirm_label.text)
		if scene.confirm_label.text.is_empty():
			problems += 1
		print("кнопки: «%s» и «%s»" % [scene.confirm_ok_btn.text, scene.confirm_no_btn.text])
		if scene.confirm_ok_btn.text.is_empty() or scene.confirm_no_btn.text.is_empty():
			problems += 1
		print("ИТОГ: %s" % ("ок" if problems == 0 else "проблем: %d" % problems))
		return true
	return false
