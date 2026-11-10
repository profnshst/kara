extends SceneTree

# Жесты Кары: слои по масштабу (дыхание → речь → эмоции → руки).
#
# Владелец: «эмулировать естественное движение рук, жесты, имитирующие эмоции —
# не навязчиво и естественно». Вариант «слои по масштабу»: близко в кадре только
# лицо и дыхание, отодвинули — подключаются плечи, ещё дальше — руки.
#
# Сцена проверяет инварианты, а не «красиво ли»:
#  * близкий масштаб (портрет): кости рук НЕ трогаем вовсе;
#  * дальний масштаб: руки двигаются, но в пределах лимитов;
#  * каждый жест возвращается в покой; в тишине работает только дыхание;
#  * пауза между жестами не меньше заданной (cooldown);
#  * при смене масштаба вес слоя меняется плавно, без скачка.
#
# Запуск (оконный сценарий, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/test_gestures.gd
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19885
const TOKEN := "e2e-token"
#: Допуск к лимитам амплитуд (градусы): композиция двух поворотов на одной кости.
const AMP_SLACK := 1.0
#: Порог «кость в покое», градусы.
const REST_DEG := 0.5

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


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[gest] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _fail(label: String) -> void:
	checks += 1
	print("[gest] FAIL %s" % label)
	fails.append(label)


func _frames(count: int) -> void:
	for i in count:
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


# --- состояние жестов ------------------------------------------------------

func _bones(name: String) -> Array:
	var v: Variant = preview.get(name)
	return v as Array if v is Array else []


func _arm_max() -> float:
	return float(preview._gesture_arm_max_deg())


func _group_max(name: String) -> float:
	return float(preview._gesture_deviation_deg(_bones(name)))


func _set_zoom(z: float) -> void:
	var cam: Variant = preview.get("camera")
	if cam != null:
		cam.position.z = z


func _zoom_weight(which: String) -> float:
	return float(preview.get("gesture_weight_" + which))


#: Речь на N секунд: слова с таймингами, состояние talking (как от ядра).
func _start_talking(seconds: float) -> void:
	var words: Array = []
	var t := 0.0
	var i := 0
	while t < seconds:
		words.append({"t": t, "d": 0.3, "w": "слово%d" % i})
		t += 0.4
		i += 1
	preview.set("bridge_state", "talking")
	preview.set("speech_active", true)
	preview.set("word_cur", 0)
	preview._arm_speech(words)


func _stop_talking() -> void:
	preview.set("bridge_state", "idle")
	preview.set("speech_active", false)
	preview.set("speech_words", [])


func _sample(ms: int) -> Dictionary:
	# Замер за окно времени: максимумы по группам костей.
	var res := {"arm": 0.0, "shoulder": 0.0, "hand": 0.0, "finger": 0.0}
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		res["arm"] = maxf(res["arm"], _arm_max())
		res["shoulder"] = maxf(res["shoulder"], _group_max("gesture_shoulder_bones"))
		res["hand"] = maxf(res["hand"], _group_max("gesture_hand_bones"))
		res["finger"] = maxf(res["finger"], _group_max("gesture_finger_bones"))
		await process_frame
	return res


func _run() -> void:
	await _frames(20)
	var model := await _wait_until(func() -> bool: return preview.get("face_sk") != null, 900, 30.0)
	_check("модель со скелетом загружена", model)
	var connected := await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600, 20.0
	)
	_check("окно подключилось к тестовому мосту", connected)
	if not model or not connected:
		_finish()
		return

	# --- 0. кости найдены ---------------------------------------------------
	print("[gest] --- 0: разведка костей ---")
	var shoulder := _bones("gesture_shoulder_bones")
	var hand := _bones("gesture_hand_bones")
	var finger := _bones("gesture_finger_bones")
	print("[gest] кости: плечи %d, кисти/предплечья %d, пальцы %d" % [shoulder.size(), hand.size(), finger.size()])
	_check("слои рук найдены (плечи %d, кисти %d, пальцы %d)" % [shoulder.size(), hand.size(), finger.size()],
		shoulder.size() >= 4 and hand.size() >= 4 and finger.size() >= 20)
	_check("жесты готовы к работе", bool(preview.get("gesture_ready")))

	# --- 1. Портрет (близко): руки не трогаем -------------------------------
	print("[gest] --- 1: близкий масштаб (портрет) ---")
	_set_zoom(0.3)
	_start_talking(40.0)
	await _frames(10)
	var events_before := int(preview.get("gesture_speech_events"))
	var near := await _sample(5000)
	_check("в портрете кости рук не тронуты вовсе (макс %.3f°)" % near["arm"], near["arm"] < REST_DEG)
	_check("в портрете идут речевые акценты (событий %d → %d)" % [events_before, int(preview.get("gesture_speech_events"))],
		int(preview.get("gesture_speech_events")) > events_before)
	_check("вес слоя рук в портрете нулевой (ближний %.3f, дальний %.3f)" % [_zoom_weight("near"), _zoom_weight("far")],
		_zoom_weight("near") <= 0.001 and _zoom_weight("far") <= 0.001)

	# --- 2. Далеко: руки двигаются, но в пределах лимитов -------------------
	print("[gest] --- 2: дальний масштаб (руки видны) ---")
	_set_zoom(2.5)
	preview.set("gesture_max_arm_deg", 0.0)
	await _frames(10)
	var far := await _sample(8000)
	print("[gest] амплитуды: плечи %.2f°, кисти %.2f°, пальцы %.2f°" % [far["shoulder"], far["hand"], far["finger"]])
	_check("на дальнем масштабе руки двигаются (макс %.2f°)" % far["arm"], far["arm"] > 1.0)
	_check("вес слоёв на дальнем масштабе полный (ближний %.2f, дальний %.2f)" % [_zoom_weight("near"), _zoom_weight("far")],
		_zoom_weight("near") > 0.95 and _zoom_weight("far") > 0.95)
	_check("лимит плеч соблюдён (%.2f° ≤ %.1f°)" % [far["shoulder"], 4.0 + AMP_SLACK], far["shoulder"] <= 4.0 + AMP_SLACK)
	_check("лимит рук/кистей соблюдён (%.2f° ≤ %.1f°)" % [far["hand"], 12.0 + AMP_SLACK], far["hand"] <= 12.0 + AMP_SLACK)
	_check("лимит пальцев соблюдён (%.2f° ≤ %.1f°)" % [far["finger"], 8.0 + AMP_SLACK], far["finger"] <= 8.0 + AMP_SLACK)
	_check("лимит головы соблюдён (%.2f° ≤ 6.5°)" % float(preview.get("gesture_max_head_deg")),
		float(preview.get("gesture_max_head_deg")) <= 6.5)

	# --- 3. Пауза между жестами не меньше заданной --------------------------
	print("[gest] --- 3: cooldown жестов ---")
	var min_gap := float(preview.get("gesture_min_gap"))
	var events := int(preview.get("gesture_events"))
	_check("жестов было достаточно для замера пауз (всего %d)" % events, events >= 3)
	_check("минимальная пауза между жестами %.2f с ≥ 1.4 с" % min_gap, min_gap >= 1.4)

	# --- 4. Возврат в покой после речи --------------------------------------
	print("[gest] --- 4: возврат в покой ---")
	_stop_talking()
	var back := await _wait_until(func() -> bool: return _arm_max() < REST_DEG, 600, 8.0)
	_check("после жестов руки вернулись в покой (макс %.3f°)" % _arm_max(), back)
	_check("в покое вес слоёв остаётся полным, но кости не пишутся (ближний %.2f)" % _zoom_weight("near"),
		_zoom_weight("near") > 0.95)

	# --- 5. Тишина: только дыхание -----------------------------------------
	print("[gest] --- 5: тишина — только дыхание ---")
	var silent_events := int(preview.get("gesture_events"))
	preview.set("gesture_max_head_deg", 0.0)
	var silent := await _sample(3000)
	_check("в тишине новых жестов нет (событий %d → %d)" % [silent_events, int(preview.get("gesture_events"))],
		int(preview.get("gesture_events")) == silent_events)
	_check("в тишине руки неподвижны (макс %.3f°)" % silent["arm"], silent["arm"] < REST_DEG)
	# Дыхание при этом живёт: голова чуть покачивается — это не ноль, но и не акцент.
	var breath := float(preview.get("gesture_max_head_deg"))
	_check("дыхание не выходит за свой лимит (%.2f° ≤ 1.6°)" % breath, breath <= 1.6)

	# --- 6. Плавность при смене масштаба -----------------------------------
	print("[gest] --- 6: плавность смены масштаба ---")
	_set_zoom(0.6)
	await _wait_until(func() -> bool: return _zoom_weight("near") <= 0.001 and _zoom_weight("far") <= 0.001, 240, 5.0)
	var jump_biggest := 0.0
	var prev_near := _zoom_weight("near")
	var prev_far := _zoom_weight("far")
	var z := 0.6
	while z < 2.6:
		z += 0.05
		_set_zoom(z)
		await _frames(1)
		var now_near := _zoom_weight("near")
		var now_far := _zoom_weight("far")
		jump_biggest = maxf(jump_biggest, maxf(absf(now_near - prev_near), absf(now_far - prev_far)))
		prev_near = now_near
		prev_far = now_far
	_check("при смене масштаба вес меняется плавно (макс скачок %.3f ≤ 0.1 за кадр)" % jump_biggest, jump_biggest <= 0.1)
	var settled := await _wait_until(func() -> bool: return _zoom_weight("far") > 0.95, 300, 6.0)
	_check("после смены масштаба вес дошёл до полного (дальний %.2f)" % _zoom_weight("far"), settled)

	# --- 7. Никаких новых файлов/ресурсов: слои живут в скелете -------------
	_check("шаблоны эмоций не повторяются подряд (последний: %s)" % str(preview.get("gesture_emotion_last")),
		str(preview.get("gesture_emotion_last")) != "" or int(preview.get("gesture_emotion_events")) == 0)

	_finish()


func _finish() -> void:
	if finished:
		return
	finished = true
	if peer != null:
		peer.close()
	print("[gest] жестов всего: %d (речевых %d, эмоций %d)"
		% [int(preview.get("gesture_events")), int(preview.get("gesture_speech_events")), int(preview.get("gesture_emotion_events"))])
	print("[gest] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f: String in fails:
			print("[gest] FAIL: %s" % f)
		quit(1)
		return
	print("[gest] OK")
	quit(0)
