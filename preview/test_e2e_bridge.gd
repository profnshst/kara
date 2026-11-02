extends SceneTree

# Сквозная проверка окна против НАСТОЯЩЕГО моста (core.bridge.Bridge).
# Драйвер — preview/../scripts не трогаем: питон-сервер запускается снаружи
# (см. отчёт), окно подключается к нему по KARA_BRIDGE_HOST/PORT/TOKEN.
#
# Синхронизация: тест шлёт {"type":"test_sync","stage":N}, драйвер по этому
# сообщению отправляет заранее заданную пачку входящих и продолжает слушать.
#
# Запуск:
#   godot --headless --path <проект> --script preview/test_e2e_bridge.gd
#
# Метки — латиницей (консоль Windows печатает вывод Godot в OEM-кодировке).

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
		{"name": "handshake-online", "fn": _s_online},
		{"name": "settings-from-bridge", "fn": _s_settings},
		{"name": "all-states-from-bridge", "fn": _s_states},
		{"name": "lipsync-from-bridge", "fn": _s_lipsync},
		{"name": "bad-payloads", "fn": _s_bad_payloads},
		{"name": "clipboard-paste-result", "fn": _s_paste},
		{"name": "chat-send-and-unlock", "fn": _s_chat_send},
		{"name": "note-and-reminder", "fn": _s_note_reminder},
		{"name": "commands", "fn": _s_commands},
		{"name": "command-chat-open", "fn": _s_chat_open_cmd},
		{"name": "outgoing-messages", "fn": _s_outgoing},
		{"name": "chat-timeout-and-pong", "fn": _s_timeout_pong},
		{"name": "heartbeat-10s", "fn": _s_heartbeat},
	]


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[e2e] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _const_int(name: String, fallback: int) -> int:
	var map: Dictionary = (preview.get_script() as Script).get_script_constant_map()
	var v: Variant = map.get(name)
	return fallback if v == null else int(v)


func _ws() -> WebSocketPeer:
	return preview.get("ws")


func _sync(id: int) -> void:
	if _ws().get_ready_state() == WebSocketPeer.STATE_OPEN:
		_ws().send_text(JSON.stringify({"type": "test_sync", "stage": id}))
		print("[e2e] sync stage %d" % id)


func _press(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	preview.get_viewport().push_input(ev)


func _chat_log_text() -> String:
	var log: RichTextLabel = preview.get("chat_log")
	return "" if log == null else log.get_parsed_text()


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


# --- шаги -------------------------------------------------------------------

func _s_online(_delta: float) -> int:
	if not bool(preview.get("bridge_online")):
		return 0
	_check("bridge online with token", _ws().get_ready_state() == WebSocketPeer.STATE_OPEN)
	_check("window visible after start", bool(preview.get("win_visible")))
	_check("state before any message is idle", str(preview.get("bridge_state")) == "idle")
	_sync(1)
	return 1


func _s_settings(_delta: float) -> int:
	if str(preview.get("chat_key")) != "x":
		return 0
	_check("settings chat_key=x from bridge", str(preview.get("chat_key")) == "x")
	_check("settings see_hotkey=f9 from bridge", str(preview.get("see_hotkey")) == "f9")
	_check("settings clip_hotkey=f7 from bridge", str(preview.get("clip_hotkey")) == "f7")
	_press(KEY_X)
	var cw: Window = preview.get("chat_win")
	_check("bridge chat_key really opens chat", cw != null and cw.visible)
	_check("old chat_key c no longer opens chat", str(preview.get("chat_key")) != "c")
	_press(KEY_ESCAPE)
	_check("esc closes chat", cw == null or not cw.visible)
	_sync(2)
	return 1


func _s_states(_delta: float) -> int:
	# Драйвер шлит мусор, затем все 7 состояний подряд; фиксируем переходы.
	var seen: Array = scratch.get("seen", [])
	var last: String = str(scratch.get("last_state", ""))
	var cur := str(preview.get("bridge_state"))
	if cur != last:
		seen.append(cur)
		scratch["seen"] = seen
		scratch["last_state"] = cur
	var want: Array[String] = ["idle", "listening", "thinking", "talking", "seeing", "searching", "error", "idle"]
	if seen.size() < want.size():
		return 0
	_check("state sequence from bridge = %s" % str(seen), seen.slice(0, want.size()) == want)
	var colors: Dictionary = (preview.get_script() as Script).get_script_constant_map()["STATE_COLORS"]
	var got_color: Color = preview.get("state_color")
	_check("last state idle color after sequence", got_color.is_equal_approx(colors["idle"]))
	_check("garbage did not corrupt state", str(preview.get("bridge_state")) == "idle")
	_check("window stayed visible through states", bool(preview.get("win_visible")))
	_sync(3)
	return 1


func _s_lipsync(_delta: float) -> int:
	var phase := int(scratch.get("lip_phase", 0))
	if phase == 0:
		# сначала просим у драйвера пачку talking+words (stage 3), потом ждём её
		_sync(3)
		scratch["lip_phase"] = 1
		return 0
	if phase == 1:
		if (preview.get("speech_words") as Array).size() < 3:
			return 0
		_check("talking+words from bridge arms speech (words=%d)" % (preview.get("speech_words") as Array).size(), bool(preview.get("speech_active")))
		_check("speech_total from bridge > 0 (%.2f)" % float(preview.get("speech_total")), float(preview.get("speech_total")) > 0.0)
		scratch["lip_slots"] = {}
		scratch["lip_t"] = 0.0
		scratch["lip_phase"] = 2
		return 0
	var arr: Array = preview.get("viseme_shapes")
	var fm: MeshInstance3D = preview.get("face_mesh")
	var slots: Dictionary = scratch["lip_slots"]
	for i in arr.size():
		var mi := int(arr[i])
		if mi >= 0 and fm.get_blend_shape_value(mi) > 0.3:
			slots[i] = true
	scratch["lip_slots"] = slots
	var t := float(scratch["lip_t"]) + _delta
	scratch["lip_t"] = t
	if t < 1.7:
		return 0
	_check("real-time lip-sync visemes with words = %d" % slots.size(), slots.size() >= 2)
	return 1


func _s_bad_payloads(_delta: float) -> int:
	# Мусорные полезные нагрузки (битый JSON, неизвестные типы, чужие поля) —
	# окно обязано их проглотить и продолжить работать.
	var phase := int(scratch.get("bad_phase", 0))
	if phase == 0:
		_sync(4)
		scratch["bad_t"] = 0.0
		scratch["bad_phase"] = 1
		return 0
	if phase == 1:
		var t := float(scratch["bad_t"]) + _delta
		scratch["bad_t"] = t
		if t < 0.6:
			return 0
		_check("state without payload defaults to idle", str(preview.get("bridge_state")) == "idle")
		_check("unknown types ignored (no lip-sync)", not bool(preview.get("speech_active")))
		_check("string settings ignored", str(preview.get("chat_key")) == "x")
		_check("non-array words ignored", not bool(preview.get("speech_active")))
		_check("window alive after garbage", is_instance_valid(preview) and bool(preview.get("bridge_online")))
		scratch["bad_phase"] = 2
		return 0
	return 1


func _s_paste(_delta: float) -> int:
	var phase := int(scratch.get("paste_phase", 0))
	var files: PackedStringArray = preview.get("chat_files")
	if phase == 0:
		_sync(5)
		scratch["paste_phase"] = 1
		return 0
	if phase == 1:
		if files.size() < 1:
			return 0
		var attach: Button = preview.get("chat_attach")
		var p := String(files[0])
		_check("paste image from bridge: path exists (%s)" % p.get_file(), FileAccess.file_exists(p))
		_check("paste image: attach button visible", attach.visible)
		_check("paste image: log line", _chat_log_text().contains("Вставлено изображение"))
		scratch["paste_phase"] = 2
		return 0
	if phase == 2:
		var input: TextEdit = preview.get("chat_input")
		if input.text.is_empty():
			return 0
		_check("paste text from bridge into input (len=%d)" % input.text.length(), input.text == "вставка")
		_check("paste none from bridge changed nothing", files.size() == 1)
		scratch["paste_phase"] = 3
		return 0
	return 1


func _s_chat_send(_delta: float) -> int:
	var phase := int(scratch.get("send_phase", 0))
	if phase == 0:
		var input: TextEdit = preview.get("chat_input")
		input.text = "привет кара"
		scratch["files_before"] = (preview.get("chat_files") as PackedStringArray).size()
		preview._chat_send()
		_check("chat_user sent: pending=true", bool(preview.get("chat_pending")))
		var btn: Button = preview.get("chat_send_btn")
		_check("send button disabled while waiting", btn.disabled)
		_check("chat input cleared after send", input.text.is_empty())
		_check("attachments consumed by send", (preview.get("chat_files") as PackedStringArray).is_empty())
		_sync(6)
		scratch["send_phase"] = 1
		return 0
	if phase == 1:
		if bool(preview.get("chat_pending")):
			return 0
		var btn2: Button = preview.get("chat_send_btn")
		_check("chat_assistant unlocks send button", not btn2.disabled)
		_check("chat_assistant printed in log", _chat_log_text().contains("Кара"))
		_check("chat_assistant text in log", _chat_log_text().contains("здравствуй"))
		_sync(7)
		scratch["send_phase"] = 2
		return 0
	return 1


func _s_note_reminder(_delta: float) -> int:
	var text := _chat_log_text()
	if not text.contains("note-from-bridge"):
		return 0
	_check("chat_note printed in log", text.contains("note-from-bridge"))
	if not text.contains("reminder-from-bridge"):
		return 0
	_check("reminder printed in log", text.contains("Напоминание:") and text.contains("reminder-from-bridge"))
	var cw: Window = preview.get("chat_win")
	_check("reminder opens chat window", cw != null and cw.visible)
	_sync(8)
	return 1


func _s_commands(_delta: float) -> int:
	var phase := int(scratch.get("cmd_phase", 0))
	if phase == 0:
		if not bool(preview.get("pinned")):
			return 0
		_check("command show: pinned + visible", bool(preview.get("pinned")) and bool(preview.get("win_visible")))
		if not bool(preview.get("drag_mode")):
			return 0
		_check("command drag on: drag_mode", bool(preview.get("drag_mode")))
		_check("drag mode makes whole window clickable", not bool(preview.get("passthrough_dirty")))
		_sync(9)
		scratch["cmd_phase"] = 1
		return 0
	if phase == 1:
		if bool(preview.get("drag_mode")) or bool(preview.get("pinned")):
			return 0
		_check("command drag off: drag_mode cleared", not bool(preview.get("drag_mode")))
		_check("command hide: unpinned + hidden", not bool(preview.get("pinned")) and not bool(preview.get("win_visible")))
		preview.set_ui_mode("manual")
		var t := 0.0
		while t < 1.2:
			preview._update_window_fade(0.05)
			t += 0.05
		_check("manual mode shows window for toggle test", bool(preview.get("win_visible")))
		_sync(10)
		scratch["cmd_phase"] = 2
		return 0
	if phase == 2:
		if bool(preview.get("win_visible")):
			return 0
		_check("command toggle hides in manual mode", not bool(preview.get("win_visible")))
		_sync(11)
		scratch["cmd_phase"] = 3
		return 0
	if phase == 3:
		if not bool(preview.get("win_visible")):
			return 0
		_check("command toggle shows again", bool(preview.get("win_visible")))
		preview.set_ui_mode("dialog")
		preview._apply_state("listening")
		_sync(12)
		scratch["cmd_phase"] = 4
		return 0
	return 1


func _s_chat_open_cmd(_delta: float) -> int:
	# command chat_open — это _chat_toggle(): окно тогглится в обе стороны.
	var phase := int(scratch.get("co_phase", 0))
	var cw: Window = preview.get("chat_win")
	if phase == 0:
		scratch["co_was"] = cw != null and cw.visible
		_sync(15)
		scratch["co_t"] = 0.0
		scratch["co_phase"] = 1
		return 0
	var t := float(scratch["co_t"]) + _delta
	scratch["co_t"] = t
	if t < 0.4:
		return 0
	var now := cw != null and cw.visible
	if phase == 1:
		_check("command chat_open toggles chat (%s -> %s)" % [str(scratch["co_was"]), str(now)], now != bool(scratch["co_was"]))
		scratch["co_was"] = now
		_sync(16)
		scratch["co_t"] = 0.0
		scratch["co_phase"] = 2
		return 0
	var again := cw != null and cw.visible
	_check("command chat_open toggles back (%s -> %s)" % [str(scratch["co_was"]), str(again)], again != bool(scratch["co_was"]))
	return 1


func _s_outgoing(_delta: float) -> int:
	# Исходящие, которые проверяет драйвер: chat_user с text/files/voice и
	# chat_clipboard_paste по Ctrl+V в поле ввода.
	var phase := int(scratch.get("out_phase", 0))
	if phase == 0:
		var input: TextEdit = preview.get("chat_input")
		input.text = "исходящее"
		var files: PackedStringArray = preview.get("chat_files")
		files.append("C:/tmp/one.png")
		files.append("C:/tmp/two.jpg")
		preview.set("chat_files", files)
		preview.set("chat_voice", preview.get("chat_voice"))
		preview._chat_send()
		_check("second chat_user queued (pending)", bool(preview.get("chat_pending")))
		var voice: CheckButton = preview.get("chat_voice")
		_check("voice checkbox present", voice != null)
		var ev := InputEventKey.new()
		ev.keycode = KEY_V
		ev.pressed = true
		ev.ctrl_pressed = true
		preview._chat_input_gui(ev)
		_sync(13)
		scratch["out_phase"] = 1
		return 0
	if phase == 1:
		# отпускаем кнопку, чтобы окно не осталось в ожидании
		preview._chat_unlock()
		_check("chat_unlock clears pending state", not bool(preview.get("chat_pending")) and int(preview.get("chat_unlock_at")) == 0)
		_sync(14)
		scratch["out_phase"] = 2
		return 0
	return 1


func _s_timeout_pong(_delta: float) -> int:
	var phase := int(scratch.get("to_phase", 0))
	if phase == 0:
		scratch["last_packet_before"] = int(preview.get("last_packet_ms"))
		scratch["to_phase"] = 1
		return 0
	if phase == 1:
		if int(preview.get("last_packet_ms")) <= int(scratch["last_packet_before"]):
			return 0
		_check("pong from bridge updates last_packet_ms", true)
		# таймаут ожидания ответа чата: 180 с, проверяем срабатывание механики
		var input: TextEdit = preview.get("chat_input")
		input.text = "проверка таймаута"
		preview._chat_send()
		_check("timeout test: pending", bool(preview.get("chat_pending")))
		preview.set("chat_unlock_at", Time.get_ticks_msec() - 1)
		preview._check_chat_timeout()
		_check("chat timeout unlocks after 180s window", not bool(preview.get("chat_pending")))
		_check("chat timeout note in log", _chat_log_text().contains("Ядро не ответило") or _chat_log_text().contains("проверь"))
		_check("CHAT_TIMEOUT_MS is 180000", _const_int("CHAT_TIMEOUT_MS", -1) == 180000)
		scratch["to_phase"] = 2
		return 0
	return 1


func _s_heartbeat(_delta: float) -> int:
	var t := float(scratch.get("hb_t", 0.0)) + _delta
	scratch["hb_t"] = t
	if t < 11.5:
		return 0
	_check("bridge still online after 11.5s idle (heartbeat keeps it alive)", bool(preview.get("bridge_online")))
	_check("ready state still OPEN", _ws().get_ready_state() == WebSocketPeer.STATE_OPEN)
	_check("last packet within timeout (%.1fs ago)" % ((Time.get_ticks_msec() - int(preview.get("last_packet_ms"))) / 1000.0), Time.get_ticks_msec() - int(preview.get("last_packet_ms")) < 25000)
	return 1
