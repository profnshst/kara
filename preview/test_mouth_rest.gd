extends SceneTree

# Рот Кары не должен шевелиться между фразами.
#
# Жалоба владельца 10.11.2026: «Кара шевелит губами между фразами». Причина в
# `_animate_mouth`: как только гас `speech_active` (слова кончились, а состояние
# ещё talking) или приходил пустой/мусорный список слов, управление уходило в
# ветку общей «болтовни» случайными виземами — рот шлёпал БЕЗ звука. Это было
# видно и в паузах между словами, и в конце ответа до прихода `idle`, и когда
# порция слов отставала от звука.
#
# Теперь «болтовня» разрешена только при ПУСТОЙ временной шкале слов (файловый
# путь без слов). Если слова есть — рот идёт только по ним: в паузах закрыт,
# после последнего слова закрыт, при отставании слов закрыт.
#
# Сценарий измеряет ФАКТИЧЕСКУЮ артикуляцию по блендшейпам визем (не по флагам):
# `_mouth_amp()` берёт максимум по ненулевым слотам визем, то есть «насколько
# открыт рот». Для контроля есть проверка, что на слове рот ДЕЙСТВИТЕЛЬНО
# работает — иначе «закрытый рот» ничего не доказывал бы.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_mouth_rest.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19884
const TOKEN := "e2e-token"
#: Порог «рот закрыт»: дрожание морфов на порядок ниже артикуляции.
const REST_MAX := 0.06
#: Порог «рот работает» (на слове амплитуда 0.4…0.85).
const TALK_MIN := 0.15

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
	print("[mouth] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[mouth] FAIL %s" % label)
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


# --- измерения ------------------------------------------------------------

func _win_pos() -> float:
	return float(Time.get_ticks_usec() - int(preview.get("speech_t0"))) / 1000000.0


func _mouth_amp() -> float:
	# Насколько открыт рот по блендшейпам визем: максимум по ненулевым слотам
	# (слот 0 — «молчание», он не артикуляция).
	var mesh: Variant = preview.get("face_mesh")
	if mesh == null:
		return -1.0
	var shapes: Array = preview.get("viseme_shapes")
	var best := 0.0
	for i in shapes.size():
		if i == 0:
			continue
		var idx := int(shapes[i])
		if idx < 0:
			continue
		best = maxf(best, float(mesh.get_blend_shape_value(idx)))
	return best


func _sample_max_amp(ms: int) -> float:
	var best := 0.0
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		best = maxf(best, _mouth_amp())
		await process_frame
	return best


func _talking() -> bool:
	return str(preview.get("bridge_state")) == "talking"


func _active() -> bool:
	return bool(preview.get("speech_active"))


func _arm_phrase(words: Array, at: float = 0.0) -> void:
	# Отправляем фразу и ЖДЁМ, что окно её приняло: до этого speech_t0 ещё
	# нулевой, и _win_pos() показывает мусор (время с начала эпохи).
	var payload := {"type": "state", "state": "talking", "words": words, "at": at}
	_send(payload)
	await _wait_until(func() -> bool: return (preview.get("speech_words") as Array).size() == words.size(), 180, 4.0)
	await _frames(2)


func _settle(ms: int = 450) -> void:
	# Даём морфам догореть: после слова рот закрывается за ~0.3 с (лерп), и без
	# этой паузы замер «закрытого рта» ловит хвост предыдущей артикуляции.
	await _sleep_ms(ms)


func _run() -> void:
	await _frames(20)
	var model := await _wait_until(func() -> bool: return preview.get("face_mesh") != null, 900, 30.0)
	_check("модель загружена (есть чем измерять артикуляцию)", model)
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600,
		20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not connected:
		_finish()
		return

	# --- A. пауза между словами и контроль «на слове рот работает» ----------
	print("[mouth] --- A: пауза между словами ---")
	await _arm_phrase([{"t": 0.0, "d": 0.3, "w": "а"}, {"t": 1.5, "d": 0.3, "w": "б"}])
	await _wait_until(func() -> bool: return _win_pos() >= 0.8, 300, 6.0)
	var pause_amp := await _sample_max_amp(300)
	_check("в паузе между словами рот закрыт (амплитуда %.3f)" % pause_amp, pause_amp < REST_MAX)
	await _wait_until(func() -> bool: return _win_pos() >= 1.55, 300, 6.0)
	var word_amp := await _sample_max_amp(250)
	_check("контроль: на слове рот действительно работает (амплитуда %.3f)" % word_amp, word_amp > TALK_MIN)

	# --- A2. КОРОТКАЯ пауза: рот не сбрасывается в покой рывком --------------
	# Жалоба владельца: в коротких паузах между словами рот дёргался — сбрасывался
	# в покой мгновенно. Теперь он держит последнюю визему и мягко отпускает её
	# (затухание ~6,5/с), поэтому в паузе ~0,2 с артикуляция ещё видна.
	print("[mouth] --- A2: короткая пауза между словами ---")
	await _arm_phrase([{"t": 0.0, "d": 0.3, "w": "мама"}, {"t": 0.5, "d": 0.3, "w": "мама"}])
	await _wait_until(func() -> bool: return _win_pos() >= 0.42, 300, 6.0)
	var short_gap_amp := await _sample_max_amp(60)
	_check("в короткой паузе (~0,15 с) рот НЕ сброшен в покой (амплитуда %.3f)" % short_gap_amp, short_gap_amp > 0.2)
	await _wait_until(func() -> bool: return _win_pos() >= 0.6, 300, 6.0)
	var second_word_amp := await _sample_max_amp(200)
	_check("следующее слово подхватывает артикуляцию (амплитуда %.3f)" % second_word_amp, second_word_amp > TALK_MIN)

	# --- B. после последнего слова, до idle ---------------------------------
	print("[mouth] --- B: слова кончились, состояние ещё talking ---")
	await _wait_until(func() -> bool: return _win_pos() >= 2.4, 300, 6.0)
	var tail_amp := await _sample_max_amp(600)
	_check("после последнего слова и до idle рот закрыт (амплитуда %.3f)" % tail_amp, tail_amp < REST_MAX)
	_check("речь погашена, но состояние всё ещё talking", not _active() and _talking())
	_check("болтовня не включилась (viseme_idx = %s)" % str(preview.get("viseme_idx")), int(preview.get("viseme_idx")) == -1)

	# --- C. слова отстают от звука -----------------------------------------
	print("[mouth] --- C: порция слов отстала от звука ---")
	await _arm_phrase([{"t": 0.0, "d": 0.3, "w": "и"}])
	await _wait_until(func() -> bool: return _win_pos() >= 1.0, 300, 6.0)
	var lag_amp := await _sample_max_amp(500)
	_check("при отставании слов рот закрыт, а не шлёпает (амплитуда %.3f)" % lag_amp, lag_amp < REST_MAX)
	_check("болтовня не включилась и здесь (viseme_idx = %s)" % str(preview.get("viseme_idx")), int(preview.get("viseme_idx")) == -1)

	# --- C2. досылка слов возвращает артикуляцию ---------------------------
	print("[mouth] --- C2: досылка слов ---")
	var pos := _win_pos()
	_send({
		"type": "state", "state": "talking", "append": true, "at": pos,
		"words": [{"t": pos + 0.2, "d": 0.6, "w": "у"}],
	})
	await _frames(4)
	var resumed := await _sample_max_amp(700)
	_check("досылка слов снова открывает рот (амплитуда %.3f)" % resumed, resumed > TALK_MIN)

	# --- D. пустой список слов: болтовня нужна (файловый путь без слов) ----
	print("[mouth] --- D: слов нет вовсе — болтовня разрешена ---")
	preview.set("speech_words", [])
	preview.set("speech_active", false)
	preview.set("viseme_idx", -1)
	_send({"type": "state", "state": "talking", "text": "файл без слов", "words": []})
	await _frames(4)
	var chatter_amp := await _sample_max_amp(1200)
	_check("при пустых словах «болтовня» работает (амплитуда %.3f)" % chatter_amp, chatter_amp > 0.2)
	_check("и это именно болтовня, а не случайность (viseme_idx = %s)" % str(preview.get("viseme_idx")),
		int(preview.get("viseme_idx")) >= 0)

	# --- E. idle закрывает рот даже в болтовне ------------------------------
	print("[mouth] --- E: idle ---")
	_send({"type": "state", "state": "idle"})
	await _wait_until(func() -> bool: return not _talking(), 120, 3.0)
	await _settle(450)
	var idle_amp := await _sample_max_amp(400)
	_check("после idle рот закрыт (амплитуда %.3f)" % idle_amp, idle_amp < REST_MAX)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[mouth] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[mouth] FAIL: %s" % f)
		quit(1)
		return
	print("[mouth] OK")
	quit(0)
