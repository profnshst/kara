extends SceneTree

# Проверка области окна (passthrough → SetWindowRgn) на НАСТОЯЩЕМ окне.
# Запускать БЕЗ --headless: в headless DisplayServer.window_* ничего не делают.
#
# Синхронизация с внешним наблюдателем (python, GDI): на каждой фазе сцена
# печатает строку "PHASE <имя> ..." и ждёт файл ack_<имя> в KARA_E2E_ACK_DIR.
# Наблюдатель в этот момент читает GetWindowRgn и снимает экран.
#
# Окружение:
#   KARA_E2E_ACK_DIR — каталог для файлов подтверждения (обязателен)
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var fails: Array[String] = []
var checks := 0
var phase := 0
var t := 0.0
var ack_dir := ""
var original_pos := Vector2i.ZERO
var setup_done := false
var scratch_dir := Vector3.ZERO
var phases: Array = []


func _initialize() -> void:
	ack_dir = OS.get_environment("KARA_E2E_ACK_DIR").strip_edges().replace("\\", "/")
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	# Тесты не должны трогать user://settings.cfg пользователя.
	preview.set("settings_writes", false)
	phases = [
		{"name": "loaded", "fn": _p_loaded, "kind": "rect"},
		{"name": "hint", "fn": _p_hint, "kind": "full"},
		{"name": "backdrop", "fn": _p_backdrop, "kind": "full"},
		{"name": "drag", "fn": _p_drag, "kind": "full"},
		{"name": "zoom_near", "fn": _p_zoom_near, "kind": "rect"},
		{"name": "zoom_far", "fn": _p_zoom_far, "kind": "rect"},
		{"name": "moved", "fn": _p_moved, "kind": "rect"},
		{"name": "clamped", "fn": _p_clamped, "kind": "rect"},
		{"name": "gaze_left", "fn": _p_gaze_left, "kind": "rect"},
		{"name": "gaze_right", "fn": _p_gaze_right, "kind": "rect"},
		{"name": "onscreen", "fn": _p_onscreen, "kind": "rect"},
		{"name": "offscreen", "fn": _p_offscreen, "kind": "rect"},
		{"name": "restored", "fn": _p_restored, "kind": "rect"},
		{"name": "hidden", "fn": _p_hidden, "kind": "offscreen"},
		{"name": "model_error", "fn": _p_model_error, "kind": "full"},
	]


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[vis] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _win_size() -> Vector2:
	return Vector2(DisplayServer.window_get_size())


func _rect_ok(r: Rect2) -> bool:
	var win := _win_size()
	if win.x <= 0.0 or win.y <= 0.0:
		return false
	if r.size.x <= 0.0 or r.size.y <= 0.0:
		return false
	var inside := Rect2(Vector2.ZERO, win)
	if not inside.encloses(r):
		return false
	var area := (r.size.x * r.size.y) / maxf(win.x * win.y, 1.0)
	return area >= 0.15


func _rect() -> Rect2:
	return preview._silhouette_rect()


func _poly_text() -> String:
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	var parts: Array[String] = []
	for p in poly:
		parts.append("(%.1f,%.1f)" % [p.x, p.y])
	return "%d[%s]" % [poly.size(), ",".join(parts)]


func _phase_line(name: String, kind: String, note: String) -> void:
	var r := _rect()
	var win := _win_size()
	var area := 0.0
	if win.x > 0.0 and win.y > 0.0:
		area = (r.size.x * r.size.y) / (win.x * win.y) * 100.0
	var pos := DisplayServer.window_get_position()
	print("PHASE %s kind=%s win=%dx%d pos=%d,%d rect=%.1f,%.1f,%.1fx%.1f area_pct=%.1f poly=%s alpha=%.2f %s" % [
		name, kind, int(win.x), int(win.y), pos.x, pos.y,
		r.position.x, r.position.y, r.size.x, r.size.y, area,
		_poly_text(), float(preview.get("win_alpha")), note])


func _wait_ack(name: String, delta: float) -> bool:
	if ack_dir.is_empty():
		return true
	if FileAccess.file_exists(ack_dir.path_join("ack_" + name)):
		return true
	t += delta
	return t > 8.0


func _process(delta: float) -> bool:
	if phase >= phases.size():
		return _finish()
	var ph: Dictionary = phases[phase]
	if not setup_done:
		var ready: bool = (ph["fn"] as Callable).call(delta)
		if not ready:
			return false
		setup_done = true
		# даём кадр, чтобы окно применило область до того, как её прочтут снаружи
		return false
	t += delta
	if not _wait_ack(str(ph["name"]), delta):
		return false
	print("[vis] --- phase %s done" % str(ph["name"]))
	phase += 1
	setup_done = false
	t = 0.0
	return false


func _finish() -> bool:
	print("[vis] checks=%d fails=%d" % [checks, fails.size()])
	if fails.is_empty():
		print("[vis] ALL PASS")
	else:
		print("[vis] FAILED: %s" % str(fails))
	if preview != null and is_instance_valid(preview):
		preview.queue_free()
	quit(0 if fails.is_empty() else 1)
	return true


# --- фазы -------------------------------------------------------------------

func _p_loaded(_delta: float) -> bool:
	if preview.get("avatar") == null:
		return false
	var r := _rect()
	_check("loaded: silhouette rect valid (area %.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("loaded: passthrough is silhouette rect (%d points)" % poly.size(), poly.size() == 4)
	original_pos = DisplayServer.window_get_position()
	_phase_line("loaded", "rect", "window_size=%s" % str(_win_size()))
	return true


func _p_hint(_delta: float) -> bool:
	preview.set("hint_shown", true)
	preview._update_hint()
	preview._apply_passthrough(float(preview.get("win_alpha")) > 0.0)
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("hint on: passthrough covers whole window (%d points)" % poly.size(), poly.size() == 0)
	_check("hint on: hint visible", (preview.get("hint") as Label).visible)
	_phase_line("hint", "full", "hint=%s" % str((preview.get("hint") as Label).visible))
	return true


func _p_backdrop(_delta: float) -> bool:
	preview.set("hint_shown", false)
	preview._update_hint()
	(preview.get("backdrop") as ColorRect).visible = true
	preview._apply_passthrough(float(preview.get("win_alpha")) > 0.0)
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("backdrop on: passthrough covers whole window (%d points)" % poly.size(), poly.size() == 0)
	_phase_line("backdrop", "full", "backdrop=%s" % str((preview.get("backdrop") as ColorRect).visible))
	return true


func _p_drag(_delta: float) -> bool:
	(preview.get("backdrop") as ColorRect).visible = false
	preview._set_drag_mode(true)
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("drag on: passthrough covers whole window (%d points)" % poly.size(), poly.size() == 0)
	_phase_line("drag", "full", "drag_mode=true")
	return true


func _p_zoom_near(_delta: float) -> bool:
	preview._set_drag_mode(false)
	var cam: Camera3D = preview.get("camera")
	cam.position.z = float(preview.get("cam_min"))
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	var r := _rect()
	_check("zoom near: rect valid (%.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	_check("zoom near: passthrough is rect (%d points)" % (preview.get("passthrough_poly") as PackedVector2Array).size(), (preview.get("passthrough_poly") as PackedVector2Array).size() == 4)
	_phase_line("zoom_near", "rect", "cam_z=%.2f" % cam.position.z)
	return true


func _p_zoom_far(_delta: float) -> bool:
	var cam: Camera3D = preview.get("camera")
	cam.position.z = float(preview.get("cam_max"))
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	var r := _rect()
	_check("zoom far: rect valid (%.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	_phase_line("zoom_far", "rect", "cam_z=%.2f" % cam.position.z)
	return true


func _p_clamped(_delta: float) -> bool:
	# Клам позиции окна: заведомо за экран — окно обязано остаться в рабочей области.
	var size := _win_size()
	preview._place_window(Vector2(-9000.0, -9000.0))
	var pos := DisplayServer.window_get_position()
	var screen := DisplayServer.window_get_current_screen()
	var bounds := DisplayServer.screen_get_usable_rect(screen)
	var inside := (pos.x >= bounds.position.x - int(size.x) + 140 - 2
		and pos.x <= bounds.end.x - 140 + 2
		and pos.y >= bounds.position.y
		and pos.y <= bounds.end.y - 140 + 2)
	_check("clamped: position %s inside usable rect %s" % [str(pos), str(bounds)], inside)
	_phase_line("clamped", "rect", "requested=-9000,-9000 got=%d,%d bounds=%s" % [pos.x, pos.y, str(bounds)])
	return true


func _p_gaze_left(_delta: float) -> bool:
	# Окно после клампа стоит у левого края: возвращаем его на место, иначе
	# курсор упирается в край экрана и обе точки замера совпадают.
	DisplayServer.window_set_position(original_pos)
	Input.warp_mouse(Vector2(60, float(int(_win_size().y) / 2)))
	preview.set("gaze_mode", "cursor")
	preview.set("gaze_wait", 1.0e9)
	var head_bone := int(preview.get("head_bone"))
	var head_pos: Vector3 = (preview.get("face_sk") as Skeleton3D).get_bone_global_pose(head_bone).origin
	var dir: Vector3 = preview._cursor_direction(head_pos)
	scratch_dir = dir
	_check("gaze left: direction unit (%.3f)" % dir.length(), absf(dir.length() - 1.0) < 0.01)
	_phase_line("gaze_left", "rect", "mouse=%s dir=%.3f,%.3f,%.3f" % [str(preview.get_viewport().get_mouse_position()), dir.x, dir.y, dir.z])
	return true


func _p_gaze_right(_delta: float) -> bool:
	Input.warp_mouse(Vector2(float(int(_win_size().x) - 40), float(int(_win_size().y) / 2)))
	var head_bone := int(preview.get("head_bone"))
	var head_pos: Vector3 = (preview.get("face_sk") as Skeleton3D).get_bone_global_pose(head_bone).origin
	var dir: Vector3 = preview._cursor_direction(head_pos)
	_check("gaze follows cursor: left.x=%.2f right.x=%.2f differ" % [scratch_dir.x, dir.x], absf(dir.x - scratch_dir.x) > 0.4)
	_check("gaze follows cursor: directions are unit",
		absf(dir.length() - 1.0) < 0.01 and absf(scratch_dir.length() - 1.0) < 0.01)
	_phase_line("gaze_right", "rect", "mouse=%s dir=%.3f,%.3f,%.3f" % [str(preview.get_viewport().get_mouse_position()), dir.x, dir.y, dir.z])
	return true


func _p_moved(_delta: float) -> bool:
	var cam: Camera3D = preview.get("camera")
	cam.position.z = 0.28
	DisplayServer.window_set_position(original_pos + Vector2i(40, 30))
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	var r := _rect()
	_check("after move: rect valid (%.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	_phase_line("moved", "rect", "moved by 40,30")
	return true


func _p_offscreen(_delta: float) -> bool:
	DisplayServer.window_set_position(Vector2i(-4000, -4000))
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	_phase_line("offscreen", "rect", "window moved off screen")
	return true


func _p_onscreen(_delta: float) -> bool:
	DisplayServer.window_set_position(original_pos)
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	var r := _rect()
	_check("on screen again: rect valid (%.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	_phase_line("onscreen", "rect", "back on screen")
	return true


func _p_model_error(_delta: float) -> bool:
	var old_avatar: Node = preview.get("avatar")
	preview._model_error("визуальная проверка")
	if old_avatar != null and is_instance_valid(old_avatar):
		old_avatar.queue_free()
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("model error: passthrough covers whole window (%d points)" % poly.size(), poly.size() == 0)
	_check("model error: hint with error visible", (preview.get("hint") as Label).visible)
	_check("model error: window still visible", float(preview.get("win_alpha")) > 0.9)
	_phase_line("model_error", "full", "model_error set")
	return true


func _p_restored(_delta: float) -> bool:
	preview._load_model(0)
	preview.set("passthrough_dirty", true)
	preview._update_passthrough()
	var r := _rect()
	_check("restored: rect valid after model reload (%.1f%%)" % ((r.size.x * r.size.y) / maxf(_win_size().x * _win_size().y, 1.0) * 100.0), _rect_ok(r))
	_phase_line("restored", "rect", "model reloaded")
	return true


func _p_hidden(_delta: float) -> bool:
	preview._set_win_visible(false)
	var t2 := 0.0
	while t2 < 1.5:
		preview._update_window_fade(0.05)
		t2 += 0.05
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	_check("hidden: passthrough is the off-window shape (%d points)" % poly.size(), poly.size() == 3)
	_check("hidden: alpha is zero (%.3f)" % float(preview.get("win_alpha")), float(preview.get("win_alpha")) <= 0.001)
	_phase_line("hidden", "offscreen", "window faded out")
	return true
