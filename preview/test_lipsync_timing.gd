extends SceneTree

# Липсинк: губы должны идти по РЕАЛЬНОМУ звуку, а не по моменту прихода сообщения.
#
# Жалоба владельца 09.11: «мимика рта не совпадает с озвучкой». Причина: ядро
# шлёт первое сообщение со словами сразу после первого куска PCM, ДО того как
# звук дошёл до колонок (рабочий поток PortAudio открывает поток, пишет первый
# блок 0,1 с и лишь потом звук проходит буфер устройства). Окно же якорило часы
# речи на момент прихода сообщения — то есть губы уезжали вперёд на всю фразу.
#
# Этот сценарий — замер, а не только проверка: он поднимает свой мост, играет
# роль ядра (шлёт сообщения ровно так, как это делает `_stream_speak`) и на
# каждом шаге сравнивает часы речи окна с «положением звука». Печатает смещение
# ДО (поля «at» нет — прежнее поведение) и ПОСЛЕ (ядро передаёт метку «at»).
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_lipsync_timing.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19882
const TOKEN := "e2e-token"
#: Замер на живой машине: старт потока 0,012 с + первая запись блока 0,127 с +
#: буфер PortAudio 0,182 с ≈ столько губы уходили вперёд (сообщение раньше звука).
const DEVICE_LEAD_S := 0.30
#: Длина фразы в замере: 20 слов по 0,4 с.
const PHRASE_WORDS := 20
const WORD_STEP_S := 0.4
#: Порция досылки слов — как в ядре: 3 слова.
const WORDS_PER_BATCH := 3

var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
var fails: Array[String] = []
var checks := 0
var booted := false
var started := false
var finished := false


func _initialize() -> void:
	_boot()


func _process(_delta: float) -> bool:
	_boot()
	if finished:
		return true
	_pump_server()
	if not started and preview != null:
		started = true
		_run()
	return false


func _boot() -> void:
	if booted:
		return
	booted = true
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", TOKEN)
	if server.listen(PORT, "127.0.0.1") != OK:
		_fail("не удалось занять порт %d" % PORT)
		_finish()
		return
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		_fail("res://preview/preview.tscn не загрузилась")
		_finish()
		return
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _pump_server() -> void:
	while server.is_connection_available():
		var conn := server.take_connection()
		if conn == null:
			continue
		peer = WebSocketPeer.new()
		var err := peer.accept_stream(conn)
		if err != OK:
			_fail("accept_stream вернул код %d" % err)
	if peer != null:
		peer.poll()


func _send(payload: Dictionary) -> void:
	if peer == null or peer.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_fail("нет открытого соединения для отправки state")
		return
	peer.send_text(JSON.stringify(payload))


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[lip] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[lip] FAIL %s" % label)
	fails.append(label)


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _sleep_ms(ms: int) -> void:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		await process_frame


func _wait_until(pred: Callable, max_frames: int = 300, max_seconds: float = 6.0) -> bool:
	var t0 := Time.get_ticks_msec()
	for i in max_frames:
		if bool(pred.call()):
			return true
		await process_frame
		if float(Time.get_ticks_msec() - t0) / 1000.0 > max_seconds:
			break
	return bool(pred.call())


# --- состояние речи окна --------------------------------------------------

func _t0() -> int:
	return int(preview.get("speech_t0"))


func _total() -> float:
	return float(preview.get("speech_total"))


func _active() -> bool:
	return bool(preview.get("speech_active"))


func _cursor() -> int:
	return int(preview.get("word_cur"))


func _words() -> Array:
	return preview.get("speech_words")


func _win_pos() -> float:
	# Положение «звука» по часам окна.
	return float(Time.get_ticks_usec() - _t0()) / 1000000.0


func _expected_word(pos: float) -> int:
	var idx := 0
	var words: Array = _words()
	for i in words.size():
		if float(words[i]["t"]) <= pos:
			idx = i
	return idx


func _make_words() -> Array:
	var out: Array = []
	for i in PHRASE_WORDS:
		out.append({
			"t": WORD_STEP_S * i,
			"d": WORD_STEP_S * 0.7,
			"w": String.chr(0x430 + (i % 8)),
		})
	return out


# --- прогон одной фразы ---------------------------------------------------

func _run_phrase(mode: String) -> Dictionary:
	# mode: "no_at"     — прежнее поведение (поля «at» нет) — это замер «ДО»;
	#       "at_neg"    — ядро сразу сообщает, что звук ещё не начался (at = -0.3);
	#       "at_start"  — ядро пишет в момент старта звука (ждёт DEVICE_LEAD_S, at = 0).
	# Во всех режимах звук реально начинается через DEVICE_LEAD_S после первого
	# сообщения — именно так ведёт себя рабочий поток PortAudio (замер на живой
	# машине: открытие потока + первая запись блока + буфер устройства).
	var all_words := _make_words()
	var sent := 0
	var sound_start := 0
	var first := {
		"type": "state", "state": "talking", "text": "фраза для замера",
		"words": all_words.slice(0, WORDS_PER_BATCH),
	}
	if mode == "at_start":
		# Ядро пишет не сразу, а по метке «первый звук уже ушёл в устройство».
		await _sleep_ms(int(DEVICE_LEAD_S * 1000.0))
		sound_start = Time.get_ticks_usec()
		first["at"] = 0.0
	else:
		sound_start = Time.get_ticks_usec() + int(DEVICE_LEAD_S * 1000000.0)
		if mode == "at_neg":
			first["at"] = -DEVICE_LEAD_S
	sent = WORDS_PER_BATCH
	_send(first)
	await _frames(2)

	var worst := 0.0
	var worst_signed := 0.0
	var sum := 0.0
	var samples := 0
	var cursor_mismatch := 0
	var next_batch_at := WORD_STEP_S * (WORDS_PER_BATCH - 1)
	var waited := 0
	while sent < all_words.size() or waited < 6:
		await _sleep_ms(200)
		var audio_pos := float(Time.get_ticks_usec() - sound_start) / 1000000.0
		# Сравниваемся только когда звук уже идёт: до его старта ошибка часов не
		# измеряется (окно честно ждёт или, при отсутствии метки, уже убежало).
		if audio_pos >= 0.0:
			var err := _win_pos() - audio_pos
			if absf(err) > worst:
				worst = absf(err)
				worst_signed = err
			sum += err
			samples += 1
			if absf(float(_cursor() - _expected_word(audio_pos))) > 1.0:
				cursor_mismatch += 1
		if sent < all_words.size() and audio_pos >= next_batch_at:
			var batch := all_words.slice(sent, sent + WORDS_PER_BATCH)
			if batch.size() > 0:
				sent += batch.size()
				next_batch_at = WORD_STEP_S * (sent - 1)
				var payload := {"type": "state", "state": "talking", "words": batch, "append": true}
				if mode != "no_at":
					# Ядро каждый раз сообщает, где сейчас звук.
					payload["at"] = audio_pos
				_send(payload)
		if int(audio_pos) - waited >= 1:
			waited = int(audio_pos)
	return {
		"mode": mode,
		"worst": worst,
		"worst_signed": worst_signed,
		"mean": sum / maxf(float(samples), 1.0),
		"samples": samples,
		"cursor_mismatch": cursor_mismatch,
		"total": _total(),
	}


func _describe(r: Dictionary) -> void:
	print("[lip] фраза «%s»: замеров %d, среднее смещение %+.3f с, худшее %+.3f с (по модулю %.3f с), слов %d, длина %.1f с"
		% [r["mode"], r["samples"], r["mean"], r["worst_signed"], r["worst"], _words().size(), r["total"]])


func _run() -> void:
	await _frames(20)
	# Без модели _animate_mouth не двигает курсор — ждём загрузки.
	var model := await _wait_until(func() -> bool: return preview.get("face_mesh") != null, 900, 30.0)
	_check("модель загружена (губы есть чем двигать)", model)
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600,
		20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not connected:
		_finish()
		return

	# --- 1. «ДО»: поля at нет, окно якорится на приход сообщения -------------
	print("[lip] --- замер ДО (поля at нет, как в 1.7.22) ---")
	var before := await _run_phrase("no_at")
	_describe(before)
	_check("ДО: губы уходят вперёд сильнее цели 0,15 с (смещение %+.3f с)" % before["mean"],
		before["mean"] > 0.15)
	_check("ДО: худший уход не меньше задержки устройства (~%.2f с): %.3f с" % [DEVICE_LEAD_S, before["worst"]],
		before["worst"] > DEVICE_LEAD_S * 0.5)

	# --- 2. «ПОСЛЕ»: ядро сразу сообщает, что звук ещё не начался -----------
	print("[lip] --- замер ПОСЛЕ (at = -%.2f, звук начнётся позже) ---" % DEVICE_LEAD_S)
	var after_neg := await _run_phrase("at_neg")
	_describe(after_neg)
	_check("ПОСЛЕ (at отрицательный): смещение в пределах 0,15 с (худшее %.3f с)" % after_neg["worst"],
		after_neg["worst"] < 0.15)
	_check("ПОСЛЕ (at отрицательный): губы не убегают вперёд (среднее %+.3f с)" % after_neg["mean"],
		absf(after_neg["mean"]) < 0.05)
	_check("ПОСЛЕ (at отрицательный): смещение стало меньше, чем было (%.3f → %.3f с)" % [before["worst"], after_neg["worst"]],
		after_neg["worst"] < before["worst"])
	_check("окно применило метку ядра (пересчётов часов: %d)" % int(preview.get("lipsync_resyncs")),
		int(preview.get("lipsync_resyncs")) > 0)

	# --- 3. «ПОСЛЕ»: ядро пишет в момент старта звука (at = 0) --------------
	print("[lip] --- замер ПОСЛЕ (at = 0 в момент старта звука) ---")
	var after_start := await _run_phrase("at_start")
	_describe(after_start)
	_check("ПОСЛЕ (at в момент старта): смещение в пределах 0,15 с (худшее %.3f с)" % after_start["worst"],
		after_start["worst"] < 0.15)

	# --- 4. порционность: курсор не отстаёт и не убегает --------------------
	_check("порции слов: курсор шёл по звуку (расхождений >1 слова: %d из %d)" % [after_start["cursor_mismatch"], after_start["samples"]],
		after_start["cursor_mismatch"] == 0)
	_check("порции слов: часы держатся всю фразу (худшее %.3f с при длине %.1f с)" % [after_start["worst"], after_start["total"]],
		after_start["worst"] < 0.15 and after_start["total"] > 5.0)

	# --- 5. конец фразы: речь гаснет по последнему слову, а не раньше -------
	print("[lip] --- конец фразы ---")
	var tail_ok := await _wait_until(func() -> bool: return _win_pos() >= _total() + 0.1, 300, 6.0)
	_check("часы речи дошли до конца фразы (положение %.2f при длине %.2f с)" % [_win_pos(), _total()], tail_ok)
	var stopped := await _wait_until(func() -> bool: return not _active(), 300, 6.0)
	_check("после последнего слова речь гаснет (общая «болтовня» включается, а не висит вечно)", stopped)

	# --- 6. откат на файл: одно сообщение без append с меткой ---------------
	print("[lip] --- откат на файл (одно сообщение без append) ---")
	var file_words := [{"t": 0.0, "d": 0.4, "w": "я"}, {"t": 0.5, "d": 0.4, "w": "б"}]
	_send({"type": "state", "state": "talking", "text": "файл", "words": file_words, "at": 0.0})
	await _wait_until(func() -> bool: return _words().size() == 2, 120, 3.0)
	_check("откат на файл: слова заменились (%d)" % _words().size(), _words().size() == 2)
	var file_pos := _win_pos()
	await _frames(2)
	_check("откат на файл: часы переставлены по метке (положение %.3f с)" % file_pos, absf(file_pos) < 0.20)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[lip] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[lip] FAIL: %s" % f)
		quit(1)
		return
	print("[lip] OK")
	quit(0)
