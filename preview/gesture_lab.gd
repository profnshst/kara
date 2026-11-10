extends SceneTree

# «Лаборатория жестов»: показывает движение Кары на трёх дистанциях и сохраняет
# PNG-кадры — по ним владелец оценит жесты глазами (из кадров собирается видео).
#
# Три масштаба (как в задаче «слои по масштабу»):
#   0,28 м — портрет: видно только лицо, работают дыхание и голова/мимика;
#   1,00 м — подключаются плечи и ключицы (вес слоя частичный);
#   2,50 м — видно всё тело: подключаются предплечья, кисти и пальцы.
#
# Запуск (оконный, без --headless):
#   D:\Tools\Godot\godot.exe --path F:\Кара --script res://preview/gesture_lab.gd
# Кадры: user://gesture_lab/d028_000.png … (точный путь печатается в конце).
# Каталог можно задать переменной окружения KARA_GESTURE_LAB_DIR.
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

const PORT := 19886
const TOKEN := "e2e-token"
#: Дистанции съёмки, м.
const DISTANCES: Array[float] = [0.28, 1.0, 2.5]
#: Сколько кадров снимаем на каждой дистанции и через сколько кадров движка.
const SHOTS := 30
const SHOT_EVERY := 4
#: Длина размеченной речи, с (с запасом на все дистанции).
const TALK_SECONDS := 90.0

var preview: Variant = null
var server := TCPServer.new()
var peer: WebSocketPeer = null
var out_dir := "user://gesture_lab"
var booted := false
var started := false
var finished := false
var shots := 0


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
	var custom := OS.get_environment("KARA_GESTURE_LAB_DIR").strip_edges()
	if not custom.is_empty():
		out_dir = custom.replace("\\", "/")
	# Свой порт: живой мост владельца не трогаем.
	OS.set_environment("KARA_BRIDGE_HOST", "127.0.0.1")
	OS.set_environment("KARA_BRIDGE_PORT", str(PORT))
	OS.set_environment("KARA_BRIDGE_TOKEN", TOKEN)
	server.listen(PORT, "127.0.0.1")
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		printerr("[lab] нет res://preview/preview.tscn")
		quit(1)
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
		peer.accept_stream(conn)
	if peer != null:
		peer.poll()


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _sleep_ms(ms: int) -> void:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		await process_frame


func _wait_until(pred: Callable, max_frames: int = 600, max_seconds: float = 20.0) -> bool:
	var t0 := Time.get_ticks_msec()
	for i in max_frames:
		if bool(pred.call()):
			return true
		await process_frame
		if float(Time.get_ticks_msec() - t0) / 1000.0 > max_seconds:
			break
	return bool(pred.call())


#: Размечаем речь словами с таймингами: так работают акценты и шаблоны.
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


func _prepare_visuals() -> void:
	# Фон НЕ закрашиваем: подложка окна рисуется поверх 3D и скрыла бы аватара.
	# Кадры сохраняем с прозрачным фоном (RGBA) — при сборке видео их кладут на
	# любой фон, а сам аватар отлично виден.
	var backdrop: Variant = preview.get("backdrop")
	if backdrop != null:
		backdrop.visible = false
	preview.set("hint_shown", false)
	preview._update_hint()
	preview.set("win_visible", true)
	preview.set("win_alpha", 1.0)
	preview._apply_window_alpha()


func _shot(name: String) -> void:
	await RenderingServer.frame_post_draw
	# В сценарии SceneTree окно — это root; get_viewport() есть только у Node.
	var tex: ViewportTexture = root.get_texture()
	if tex == null:
		return
	var img: Image = tex.get_image()
	if img == null:
		return
	var path := out_dir.path_join(name)
	var err := img.save_png(path)
	if err != OK:
		printerr("[lab] не сохранился %s (код %d)" % [path, err])
		return
	shots += 1


func _run() -> void:
	await _frames(20)
	if not await _wait_until(func() -> bool: return preview.get("face_sk") != null, 900, 40.0):
		printerr("[lab] модель со скелетом не загрузилась")
		quit(1)
		return
	if not await _wait_until(
		func() -> bool: return peer != null and peer.get_ready_state() == WebSocketPeer.STATE_OPEN and bool(preview.bridge_online),
		600, 20.0
	):
		printerr("[lab] окно не подключилось к тестовому мосту")
		quit(1)
		return
	DirAccess.make_dir_recursive_absolute(out_dir)
	_prepare_visuals()
	_start_talking(TALK_SECONDS)
	# Диагностика: видно ли вообще 3D-содержимое (иначе кадры будут пустым фоном).
	var av: Variant = preview.get("avatar")
	var cam0: Variant = preview.get("camera")
	print("[lab] диагностика: avatar=%s visible=%s alpha=%.2f camera=%s backdrop=%s"
		% [str(av != null), str(av != null and bool(av.visible)), float(preview.get("win_alpha")),
		   str(cam0.position), str((preview.get("backdrop") as Variant).visible)])
	preview._schedule_content_measure(true)
	await _sleep_ms(700)
	print("[lab] замер области кадра: %s" % str(preview.get("content_rect")))
	print("[lab] каталог кадров: %s" % ProjectSettings.globalize_path(out_dir))
	print("[lab] кости: плечи %d, кисти/предплечья %d, пальцы %d"
		% [(preview.get("gesture_shoulder_bones") as Array).size(),
		   (preview.get("gesture_hand_bones") as Array).size(),
		   (preview.get("gesture_finger_bones") as Array).size()])

	var cam: Variant = preview.get("camera")
	for dist: float in DISTANCES:
		cam.position.z = dist
		preview.set("gesture_max_arm_deg", 0.0)
		var before_events := int(preview.get("gesture_events"))
		# Даём весу слоя устояться и жестам начаться.
		await _sleep_ms(700)
		var tag := "d%03d" % int(round(dist * 100.0))
		for i in SHOTS:
			await _frames(SHOT_EVERY)
			await _shot("%s_%03d.png" % [tag, i])
		print("[lab] %s м: кадров %d, жестов за клип %d, макс. отклонение рук %.2f°, вес слоёв %.2f/%.2f"
			% [dist, SHOTS, int(preview.get("gesture_events")) - before_events,
			   float(preview.get("gesture_max_arm_deg")),
			   float(preview.get("gesture_weight_near")), float(preview.get("gesture_weight_far"))])
	print("[lab] всего кадров: %d, жестов за прогон: %d (речевых %d, эмоций %d)"
		% [shots, int(preview.get("gesture_events")), int(preview.get("gesture_speech_events")), int(preview.get("gesture_emotion_events"))])
	finished = true
	quit(0)
