extends SceneTree

# Сквозная проверка окна без моста: состояния, видимость, клавиши, моргание,
# виземы, эмоции, взгляд, настройки, чат (лимиты, лог), защита, backoff.
#
# Запуск:
#   godot --headless --path <проект> --script preview/test_e2e_local.gd
#
# Метки проверок — латиницей: консоль Windows печатает вывод Godot в OEM-кодировке
# и кириллица в перехваченном логе превращается в мусор.
# Время симулируется вызовами _update_window_fade/_animate_* с шагом dt, поэтому
# прогон быстрый и детерминированный.
# Строки "[e2e] PASS|FAIL <метка>" — машинночитаемое доказательство.

var preview: Node
var fails: Array[String] = []
var checks := 0
var step := 0
var step_t := 0.0
var scratch := {}
var steps: Array = []


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	# Тесты не должны трогать user://settings.cfg пользователя.
	preview.set("settings_writes", false)
	steps = [
		{"name": "model-and-morphs", "fn": _s_model},
		{"name": "states-and-led", "fn": _s_states},
		{"name": "autohide-and-show", "fn": _s_autohide},
		{"name": "keys-while-hidden", "fn": _s_hidden_keys},
		{"name": "hint-after-fade", "fn": _s_hint_fade},
		{"name": "esc-confirm", "fn": _s_esc},
		{"name": "blink-repeats", "fn": _s_blink},
		{"name": "visemes-from-words", "fn": _s_visemes},
		{"name": "garbage-words", "fn": _s_words_garbage},
		{"name": "emotions-per-state", "fn": _s_emotions},
		{"name": "gaze", "fn": _s_gaze},
		{"name": "settings", "fn": _s_settings},
		{"name": "chat", "fn": _s_chat},
		{"name": "model-error-and-bounds", "fn": _s_model_error},
		{"name": "backoff", "fn": _s_backoff},
	]


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[e2e] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _approx(a: float, b: float, eps: float = 0.02) -> bool:
	return absf(a - b) <= eps


func _const(name: String) -> Variant:
	var map: Dictionary = (preview.get_script() as Script).get_script_constant_map()
	return map.get(name)


func _const_int(name: String, fallback: int) -> int:
	var v: Variant = _const(name)
	if v == null:
		return fallback
	return int(v)


func _sim_fade(n: int, dt: float = 0.05) -> void:
	for i in n:
		preview._update_window_fade(dt)


func _process(delta: float) -> bool:
	if step >= steps.size():
		return _finish()
	step_t += delta
	var s: Dictionary = steps[step]
	var r: int = int((s["fn"] as Callable).call(delta))
	if r == 1:
		print("[e2e] --- ok: %s" % str(s["name"]))
		step += 1
		step_t = 0.0
	elif r == 2:
		_check("step-failed: " + str(s["name"]), false)
		step += 1
		step_t = 0.0
	elif step_t > 30.0:
		_check("step-timeout: " + str(s["name"]), false)
		step += 1
		step_t = 0.0
	return false


func _finish() -> bool:
	print("[e2e] checks=%d fails=%d" % [checks, fails.size()])
	if fails.is_empty():
		print("[e2e] ALL PASS")
	else:
		print("[e2e] FAILED: %s" % str(fails))
	if preview != null and is_instance_valid(preview):
		preview.queue_free()
	quit(0 if fails.is_empty() else 1)
	return true


func _press(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	preview.get_viewport().push_input(ev)


# --- шаги -------------------------------------------------------------------

func _s_model(_delta: float) -> int:
	if preview.get("avatar") == null:
		return 0
	_check("avatar loaded", true)
	_check("face_mesh found", preview.get("face_mesh") != null)
	_check("skeleton found", preview.get("face_sk") != null)
	_check("led ring created", preview.get("led_ring") != null)
	var badge = preview.get("led_label")
	_check("badge letter created", badge != null and badge.text == "К")
	_check("badge faces camera", badge != null and badge.billboard == BaseMaterial3D.BILLBOARD_ENABLED)
	var vs: Array = preview.get("viseme_shapes")
	var filled := 0
	for v in vs:
		if int(v) >= 0:
			filled += 1
	_check("15 viseme slots (%d)" % vs.size(), vs.size() == 15)
	_check("viseme morphs resolved (%d/15)" % filled, filled >= 10)
	_check("face_idx has 9 keys", (preview.get("face_idx") as Dictionary).size() == 9)
	_check("window visible at start", bool(preview.get("win_visible")) and float(preview.get("win_alpha")) > 0.9)
	_check("wake_seen still false", not bool(preview.get("wake_seen")))
	_check("constants readable (STATE_COLORS/CHAT_MAX_FILES)", _const("STATE_COLORS") is Dictionary and _const_int("CHAT_MAX_FILES", -1) == 8)
	return 1


func _s_states(_delta: float) -> int:
	var order: Array[String] = ["idle", "listening", "thinking", "talking", "seeing", "searching", "error", "idle"]
	var colors: Dictionary = _const("STATE_COLORS")
	for st in order:
		preview._apply_state(st)
		preview._animate_led()
		var want: Color = colors[st]
		var got: Color = preview.get("state_color")
		_check("state %s accepted" % st, str(preview.get("bridge_state")) == st)
		_check("state %s led color set" % st, _approx(got.r, want.r, 0.001) and _approx(got.g, want.g, 0.001) and _approx(got.b, want.b, 0.001))
		var led_mat: Variant = preview.get("led_mat")
		if led_mat != null:
			var lc: Color = (led_mat as StandardMaterial3D).albedo_color
			# LED = min(state_color * f, 1), f в [base, base+amp] (для listening и
			# других base=1.0, то есть f >= 1). Ищем любое f, при котором цвет
			# совпадает: обрезанные по 1.0 каналы однозначного f не дают.
			var model_ok := false
			var best_f := 0.0
			for k in 201:
				var f := 0.5 + 0.005 * float(k)
				var good := true
				for ch in 3:
					if not _approx(lc[ch], minf(want[ch] * f, 1.0), 0.02):
						good = false
				if good:
					model_ok = true
					best_f = f
					break
			_check("state %s led = min(state_color*f,1) (f=%.2f, led=%s)" % [st, best_f, str(lc)], model_ok)
		_check("state %s window shown" % st, bool(preview.get("win_visible")))
		if st == "idle" and not bool(preview.get("wake_seen")):
			_check("idle before first event: autohide not armed", float(preview.get("autohide_wait")) < 0.0)
		elif st == "idle":
			_check("idle after first event: autohide armed", float(preview.get("autohide_wait")) > 0.0)
	preview._apply_state("no_such_state")
	_check("unknown state accepted without crash", str(preview.get("bridge_state")) == "no_such_state")
	preview._apply_state("idle")
	return 1


func _s_autohide(_delta: float) -> int:
	preview._apply_state("listening")
	preview._apply_state("idle")
	_check("idle arms autohide_delay=%.1f" % float(preview.get("autohide_wait")), _approx(float(preview.get("autohide_wait")), 4.0, 0.001))
	_sim_fade(20, 0.05)
	_check("after 1s window still visible", bool(preview.get("win_visible")))
	_sim_fade(90, 0.05)
	_check("after 4s window hidden", not bool(preview.get("win_visible")))
	_sim_fade(40, 0.05)
	_check("alpha reached zero (%.3f)" % float(preview.get("win_alpha")), float(preview.get("win_alpha")) <= 0.001)
	preview._apply_state("listening")
	_sim_fade(40, 0.05)
	_check("event brings window back (alpha=%.2f)" % float(preview.get("win_alpha")), bool(preview.get("win_visible")) and float(preview.get("win_alpha")) > 0.99)
	# Пока Кара говорит (или ещё звучит её речь), окно не прячем: отсчёт идёт
	# только в покое. Владелец: при длинном ответе окно закрывалось, пока он читает.
	preview._apply_state("talking")
	preview.set("speech_active", true)
	preview.set("autohide_wait", 0.05)
	_sim_fade(80, 0.05)
	_check("talking: отсчёт автоскрытия заморожен (%.2f) и окно видно" % float(preview.get("autohide_wait")),
		_approx(float(preview.get("autohide_wait")), 0.05, 0.001) and bool(preview.get("win_visible")))
	# Ядро прислало idle, но звук ещё идёт — окно тоже не прячем.
	preview._apply_state("idle")
	preview.set("speech_active", true)
	preview.set("autohide_wait", 0.05)
	_sim_fade(80, 0.05)
	_check("idle с ещё звучащей речью: окно не спряталось", bool(preview.get("win_visible")))
	# Речь закончилась — отсчёт идёт и окно скрывается через ~4 с.
	preview.set("speech_active", false)
	preview._apply_state("idle")
	_sim_fade(120, 0.05)
	_check("после речи окно снова скрывается", not bool(preview.get("win_visible")))
	return 1


func _s_hidden_keys(_delta: float) -> int:
	# Диалоговый режим + скрытое окно: вернуть Кару можно только клавишами
	# возврата (M/H/F1), остальные при win_alpha=0 игнорируются.
	preview.set("hint_shown", false)
	preview._update_hint()
	preview.set_ui_mode("dialog")
	preview._set_win_visible(false)
	_sim_fade(40, 0.05)
	_check("window hidden for key test", float(preview.get("win_alpha")) <= 0.001)
	_press(KEY_B)
	_check("hidden window ignores B", not bool(preview.get("backdrop").visible))
	_press(KEY_F1)
	_check("hidden window: F1 works (return key)", bool(preview.get("hint_shown")))
	_press(KEY_F1)
	_check("hidden window: F1 toggles hint off again", not bool(preview.get("hint_shown")))
	# M в диалоговом режиме переводит в ручной и показывает окно
	_press(KEY_M)
	_check("hidden window: M switches to manual", str(preview.get("ui_mode")) == "manual")
	_check("hidden window: M shows window", bool(preview.get("win_visible")))
	_sim_fade(40, 0.05)
	_check("hidden window: M raised alpha (%.2f)" % float(preview.get("win_alpha")), float(preview.get("win_alpha")) > 0.99)
	# M обратно в диалоговый — окно снова скрывается до события ядра
	_press(KEY_M)
	_check("M switches back to dialog", str(preview.get("ui_mode")) == "dialog")
	_sim_fade(40, 0.05)
	_check("dialog mode hides window again", not bool(preview.get("win_visible")))
	preview._apply_state("listening")
	_sim_fade(40, 0.05)
	_check("state event shows window again", bool(preview.get("win_visible")) and float(preview.get("win_alpha")) > 0.99)
	preview.set_ui_mode("manual")
	_sim_fade(40, 0.05)
	_press(KEY_H)
	_check("manual: H hides window", not bool(preview.get("win_visible")))
	_sim_fade(40, 0.05)
	_press(KEY_H)
	_check("manual: H shows window", bool(preview.get("win_visible")))
	_sim_fade(40, 0.05)
	_press(KEY_F1)
	var hint: Label = preview.get("hint")
	_check("F1 enables hint", bool(preview.get("hint_shown")) and hint.visible)
	_check("F1 text has mode and state", hint.text.contains("Режим:") and hint.text.contains("Состояние:"))
	_press(KEY_F1)
	_check("F1 disables hint", not bool(preview.get("hint_shown")) and not hint.visible)
	return 1


func _s_hint_fade(_delta: float) -> int:
	# Регрессия: _apply_window_alpha обязан уважать hint_shown, иначе после
	# цикла «затухание → показ» на экране остаётся подсказка с чужим текстом.
	preview.set("hint_shown", false)
	preview._update_hint()
	_check("hint off initially", not bool(preview.get("hint_shown")))
	preview.set_ui_mode("manual")
	preview._set_win_visible(false)
	_sim_fade(40, 0.05)
	preview._set_win_visible(true)
	_sim_fade(40, 0.05)
	var hint: Label = preview.get("hint")
	_check("alpha=%.2f after hide/show cycle" % float(preview.get("win_alpha")), float(preview.get("win_alpha")) > 0.99)
	_check("hint did not pop up by itself (visible=%s)" % str(hint.visible), not hint.visible)
	_press(KEY_F1)
	_check("hint visible only by F1", bool(preview.get("hint_shown")) and hint.visible)
	_press(KEY_F1)
	_check("hint off after second F1", not hint.visible)
	preview.set_ui_mode("dialog")
	return 1


func _s_esc(_delta: float) -> int:
	preview.set_ui_mode("manual")
	_sim_fade(40, 0.05)
	preview.set("quit_armed_ms", 0)
	_press(KEY_ESCAPE)
	var armed := int(preview.get("quit_armed_ms"))
	_check("first Esc only arms quit", armed > 0)
	var hint: Label = preview.get("hint")
	_check("first Esc shows warning", hint.text.contains("Esc ещё раз"))
	preview.set("quit_armed_ms", Time.get_ticks_msec() - _const_int("QUIT_CONFIRM_MS", 3000) - 100)
	_press(KEY_ESCAPE)
	var armed2 := int(preview.get("quit_armed_ms"))
	_check("stale Esc re-arms instead of quitting", armed2 > Time.get_ticks_msec() - 500)
	_check("process alive after Esc (no silent quit)", is_instance_valid(preview))
	_check("quit confirm window is 3000ms", _const_int("QUIT_CONFIRM_MS", -1) == 3000)
	preview.set("quit_armed_ms", 0)
	preview.set_ui_mode("dialog")
	return 1


func _s_blink(_delta: float) -> int:
	var fm: MeshInstance3D = preview.get("face_mesh")
	if fm == null:
		_check("blink: morph present", false)
		return 2
	preview.set("blink_wait", 0.2)
	preview.set("blink_time", -1.0)
	var cycles := 0
	var was_open := true
	var max_v := 0.0
	var max_v2 := 0.0
	var idx := int(preview.get("blink_shape"))
	var idx2 := int(preview.get("blink_shape2"))
	for i in 900:  # 900 * 16 мс ≈ 14 с
		preview._animate_face(0.016)
		var v := 0.0
		if idx >= 0:
			v = fm.get_blend_shape_value(idx)
		if idx2 >= 0:
			max_v2 = maxf(max_v2, fm.get_blend_shape_value(idx2))
		max_v = maxf(max_v, v)
		if v > 0.5 and was_open:
			cycles += 1
			was_open = false
		elif v < 0.1:
			was_open = true
	_check("blink cycles over ~14s = %d (peak %.2f)" % [cycles, max_v], cycles >= 2)
	_check("blink morph actually closes eyes (peak >= 0.9)", max_v >= 0.9)
	_check("right blink morph moves too (idx=%d peak %.2f)" % [idx2, max_v2], idx2 >= 0 and max_v2 >= 0.9)
	return 1


func _s_visemes(_delta: float) -> int:
	preview._apply_state("talking")
	preview._arm_speech([
		{"t": 0.0, "d": 0.5, "w": "молоко"},
		{"t": 0.5, "d": 0.6, "w": "шумит"},
		{"t": 1.1, "d": 0.5, "w": "яблоко"},
	])
	_check("words parsed (3)", (preview.get("speech_words") as Array).size() == 3)
	_check("speech_active on", bool(preview.get("speech_active")))
	_check("speech_total ~1.6 (%.2f)" % float(preview.get("speech_total")), _approx(float(preview.get("speech_total")), 1.6, 0.05))
	var fm: MeshInstance3D = preview.get("face_mesh")
	var arr: Array = preview.get("viseme_shapes")
	var slots := {}
	var words := {}
	var now := Time.get_ticks_usec()
	for k in 60:
		var elapsed := float(k) * 0.03
		preview.set("speech_t0", now - int(elapsed * 1000000.0))
		preview._animate_mouth(0.016)
		for i in arr.size():
			var mi := int(arr[i])
			if mi >= 0 and fm.get_blend_shape_value(mi) > 0.3:
				slots[i] = true
		words[int(preview.get("word_cur"))] = true
	_check("lip-sync distinct visemes over 1.8s = %d" % slots.size(), slots.size() >= 3)
	_check("lip-sync word cursor advanced (=%d)" % int(preview.get("word_cur")), int(preview.get("word_cur")) >= 1)
	_check("lip-sync uses several word indices (%d)" % words.size(), words.size() >= 2)
	preview.set("speech_active", false)
	preview._apply_state("idle")
	for i in 40:
		preview._animate_mouth(0.016)
	var open_shapes := 0
	for i in arr.size():
		var mi := int(arr[i])
		if mi >= 0 and fm.get_blend_shape_value(mi) > 0.05:
			open_shapes += 1
	_check("mouth closed when not talking (open=%d)" % open_shapes, open_shapes == 0)
	return 1


func _s_words_garbage(_delta: float) -> int:
	# Регрессия: непустой, но мусорный список words оставлял speech_active=true
	# при пустом speech_words — _animate_mouth обращался к speech_words[0] и
	# сыпал ошибками «Index out of bounds» каждый кадр.
	preview._apply_state("talking")
	preview._arm_speech([{"t": 0.0, "d": 2.0, "w": "проверка"}])
	_check("speech active before garbage", bool(preview.get("speech_active")))
	preview._arm_speech([1, 2, 3])
	var words: Array = preview.get("speech_words")
	var active := bool(preview.get("speech_active"))
	_check("garbage words: no active speech with empty word list (active=%s words=%d)" % [str(active), words.size()], not (active and words.is_empty()))
	for i in 30:
		preview._animate_mouth(0.016)
	_check("_animate_mouth survived garbage words", is_instance_valid(preview))
	preview._apply_state("idle")
	return 1


func _s_emotions(_delta: float) -> int:
	var cases := {
		"talking": {"mouth_smile_l": 0.18, "brow_inner_up": 0.08},
		"seeing": {"eye_wide_l": 0.4, "brow_inner_up": 0.35},
		"thinking": {"brow_down_l": 0.3},
		"error": {"mouth_frown_r": 0.3, "brow_inner_up": 0.3},
		"listening": {"eye_wide_r": 0.25},
		"searching": {"eye_wide_l": 0.25},
		"idle": {"mouth_smile_r": 0.06},
	}
	for st: String in cases:
		preview._apply_state(st)
		var tgt: Dictionary = preview.get("emot_tgt")
		var want: Dictionary = cases[st]
		var ok := true
		for k: String in want:
			if not _approx(float(tgt.get(k, -1.0)), float(want[k]), 0.001):
				ok = false
		_check("emotions match state %s" % st, ok)
	preview._apply_state("error")
	var fm: MeshInstance3D = preview.get("face_mesh")
	var fi: Dictionary = preview.get("face_idx")
	var before := fm.get_blend_shape_value(int(fi["mouth_frown_l"]))
	for i in 90:
		preview._animate_emotion(0.016)
	var after := fm.get_blend_shape_value(int(fi["mouth_frown_l"]))
	_check("emotion eases to target (%.3f -> %.3f)" % [before, after], after > before and after > 0.2)
	preview._apply_state("idle")
	return 1


func _s_gaze(_delta: float) -> int:
	if preview.get("face_sk") == null or int(preview.get("head_bone")) < 0:
		_check("gaze: head bone present", false)
		return 2
	preview.set("gaze_mode", "cursor")
	preview.set("gaze_wait", 1.0e9)
	preview.set("gaze_init", false)
	var before: Vector3 = preview.get("gaze_cur")
	for i in 60:
		preview._animate_gaze(0.016)
	var after: Vector3 = preview.get("gaze_cur")
	_check("gaze direction is unit (%.3f)" % after.length(), absf(after.length() - 1.0) < 0.01)
	_check("gaze direction changed from base (%.4f)" % before.distance_to(after), before.distance_to(after) > 0.0005)
	var head_bone := int(preview.get("head_bone"))
	var head_pos: Vector3 = preview.get("face_sk").get_bone_global_pose(head_bone).origin
	var dir: Vector3 = preview._cursor_direction(head_pos)
	_check("_cursor_direction is unit (%.3f)" % dir.length(), absf(dir.length() - 1.0) < 0.01)
	preview.set("gaze_mode", "away")
	preview.set("gaze_off", Vector2(30.0, 10.0))
	preview.set("gaze_wait", 1.0e9)
	var cam_pos: Vector3 = preview.get("camera").position
	var base: Vector3 = (cam_pos - head_pos).normalized()
	for i in 120:
		preview._animate_gaze(0.016)
	var away: Vector3 = preview.get("gaze_cur")
	_check("away mode deflects gaze (%.1f deg)" % rad_to_deg(base.angle_to(away)), rad_to_deg(base.angle_to(away)) > 5.0)
	preview.set("gaze_mode", "camera")
	preview.set("gaze_wait", 2.0)
	return 1


func _s_settings(_delta: float) -> int:
	preview.set("settings_writes", false)
	var user_cfg := "user://settings.cfg"
	var abs_cfg := ProjectSettings.globalize_path(user_cfg)
	var backup := ""
	var had := FileAccess.file_exists(user_cfg)
	if had:
		var f := FileAccess.open(user_cfg, FileAccess.READ)
		backup = f.get_as_text()
		f.close()
	var cfg := ConfigFile.new()
	cfg.set_value("view", "light_scale", 99.0)
	cfg.set_value("view", "pale_mix", -5.0)
	cfg.set_value("view", "model", 42)
	cfg.set_value("view", "ui_mode", "manual")
	var err := cfg.save(user_cfg)
	_check("test user://settings.cfg written (err=%d)" % err, err == OK)
	preview.set("light_scale", 0.36)
	preview.set("pale_mix", 0.0)
	preview.set("saved_model", 0)
	preview._load_settings()
	_check("light_scale clamped 99 -> %.2f" % float(preview.get("light_scale")), _approx(float(preview.get("light_scale")), 1.2, 0.001))
	_check("pale_mix clamped -5 -> %.2f" % float(preview.get("pale_mix")), _approx(float(preview.get("pale_mix")), 0.0, 0.001))
	_check("out-of-range model index ignored", int(preview.get("saved_model")) == 0)
	_check("ui_mode from file applied", str(preview.get("ui_mode")) == "manual")
	_check("res:// defaults readable", FileAccess.file_exists("res://preview/settings.cfg"))
	var res_cfg := ConfigFile.new()
	_check("res:// defaults parse ok", res_cfg.load("res://preview/settings.cfg") == OK)
	DirAccess.remove_absolute(abs_cfg)
	DirAccess.make_dir_recursive_absolute(abs_cfg)
	preview.set("settings_writes", true)
	preview._save_settings()
	_check("save() failure does not crash window", is_instance_valid(preview))
	preview.set("settings_writes", false)
	DirAccess.remove_absolute(abs_cfg)
	if had:
		var f2 := FileAccess.open(user_cfg, FileAccess.WRITE)
		f2.store_string(backup)
		f2.close()
	_check("original user://settings.cfg restored", FileAccess.file_exists(user_cfg))
	preview.set_ui_mode("dialog")
	return 1


func _s_chat(_delta: float) -> int:
	preview._chat_open(false)
	var cw: Window = preview.get("chat_win")
	_check("chat window built and open", cw != null and cw.visible)
	_check("chat has input and send button", preview.get("chat_input") != null and preview.get("chat_send_btn") != null)
	var img := Image.create(4, 4, false, Image.FORMAT_RGBA8)
	img.fill(Color(1, 0, 0, 1))
	var abs_path := ProjectSettings.globalize_path("user://e2e_paste.png")
	img.save_png(abs_path)
	_check("test image created", FileAccess.file_exists(abs_path))
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "image", "path": abs_path})
	var files: PackedStringArray = preview.get("chat_files")
	var attach: Label = preview.get("chat_attach")
	var clear_btn: Button = preview.get("chat_attach_clear")
	var log: RichTextLabel = preview.get("chat_log")
	_check("paste image: attached (%d)" % files.size(), files.size() == 1 and files[0] == abs_path)
	_check("paste image: attach button visible", attach.visible)
	_check("paste image: log message present", log.get_parsed_text().contains("Вставлено изображение"))
	var input: TextEdit = preview.get("chat_input")
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "text", "text": "тест"})
	_check("paste text: input len=%d hex=%s" % [input.text.length(), input.text.to_utf8_buffer().hex_encode()], input.text == "тест")
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "none"})
	_check("paste none: nothing changed (len=%d)" % input.text.length(), (preview.get("chat_files") as PackedStringArray).size() == 1 and input.text == "тест")
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "image", "path": ""})
	_check("paste image without path ignored", (preview.get("chat_files") as PackedStringArray).size() == 1)
	var max_files := _const_int("CHAT_MAX_FILES", 0)
	for i in max_files + 4:
		preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "image", "path": abs_path + ".%d" % i})
	var capped: PackedStringArray = preview.get("chat_files")
	_check("attachment limit %d (now %d)" % [max_files, capped.size()], capped.size() == max_files)
	_check("attachment limit warning in log", log.get_parsed_text().contains("Максимум файлов"))
	clear_btn.pressed.emit()
	_check("attach button clears list", (preview.get("chat_files") as PackedStringArray).is_empty() and not attach.visible)
	var cap := _const_int("CHAT_MAX_LINES", -1)
	_check("chat log has a line cap (CHAT_MAX_LINES=%d)" % cap, cap > 0)
	log.clear()
	for i in cap + 60:
		preview._chat_append("line %d" % i)
	var paragraphs := log.get_paragraph_count()
	_check("chat log bounded (%d paragraphs after %d appends)" % [paragraphs, cap + 60], paragraphs <= cap + 2)
	_check("chat log keeps newest lines", log.get_parsed_text().contains("line %d" % (cap + 59)))
	_check("chat timeout is 180000ms", _const_int("CHAT_TIMEOUT_MS", -1) == 180000)
	preview._chat_hide()
	_check("chat hides", not cw.visible)
	DirAccess.remove_absolute(abs_path)
	return 1


func _s_model_error(_delta: float) -> int:
	preview._load_model(99)
	_check("_load_model(99) falls back to 0", int(preview.get("model_index")) == 0)
	_check("_load_model(99) reloads model", preview.get("avatar") != null and str(preview.get("model_error")) == "")
	preview._apply_camera(7)
	_check("_apply_camera out of range: default zoom", _approx(float(preview.get("cam_min")), 1.0, 0.001) and _approx(float(preview.get("cam_max")), 5.5, 0.001) and _approx(float(preview.get("cam_step")), 0.25, 0.001))
	_check("_apply_camera out of range: default camera", (preview.get("camera") as Camera3D).position.is_equal_approx(Vector3(0.0, 1.45, 2.7)))
	preview._apply_camera(0)
	var old_avatar: Node = preview.get("avatar")
	preview._model_error("test failure")
	if old_avatar != null and is_instance_valid(old_avatar):
		old_avatar.queue_free()
	var hint: Label = preview.get("hint")
	_check("model error: text visible", hint.visible and hint.text.contains("Не удалось загрузить модель"))
	_check("model error: window visible alpha=1", bool(preview.get("win_visible")) and _approx(float(preview.get("win_alpha")), 1.0, 0.001))
	_check("model error: model_error set", str(preview.get("model_error")) != "")
	preview._update_passthrough()
	_check("model error: passthrough recomputed", not bool(preview.get("passthrough_dirty")))
	preview._load_model(0)
	_check("model reloads after error", preview.get("avatar") != null and str(preview.get("model_error")) == "")
	return 1


func _s_backoff(_delta: float) -> int:
	preview.set("backoff_i", 0)
	var got: Array[float] = []
	for i in 6:
		got.append(preview._backoff_next())
	var want := [1.0, 2.0, 4.0, 8.0, 30.0, 30.0]
	var ok := got.size() == want.size()
	for i in got.size():
		if not _approx(got[i], float(want[i]), 0.001):
			ok = false
	_check("backoff grows 1/2/4/8/30/30: %s" % str(got), ok)
	_check("heartbeat constants 10/25 s", _approx(float(_const("HEARTBEAT_S")), 10.0, 0.001) and _approx(float(_const("BRIDGE_TIMEOUT_S")), 25.0, 0.001))
	return 1
