extends SceneTree
# Замер: что делает рот в ПАУЗЕ между словами.
#
# Жалоба владельца 03.12.2026: «липсинк работает в паузах» — рот продолжал
# артикулировать, когда звука нет. Здесь это видно числом: берём два слова с
# длинной паузой (~1,4 с) и смотрим максимум открытия рта ВНУТРИ паузы.
# 0 — рот закрыт (правильно), больше 0,15 — заметная артикуляция без звука.
#
# Запуск: godot --headless --path F:\Кара --script scripts/test_lipsync_pause.gd

var scene: Node
var frames := 0
var gap_max := 0.0
var speech_max := 0.0


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	if packed == null:
		print("LOAD FAILED preview")
		quit(1)
		return
	scene = packed.instantiate()
	root.add_child(scene)


func _openness() -> float:
	# Максимум по всем виземам: 0 — покой, 1 — полное раскрытие.
	var mesh: MeshInstance3D = scene.face_mesh
	var value := 0.0
	for i in scene.viseme_shapes.size():
		value = maxf(value, mesh.get_blend_shape_value(scene.viseme_shapes[i]))
	return value


func _process(_delta: float) -> bool:
	frames += 1
	if scene == null:
		return false
	if frames == 3:
		scene.ws.close()
		scene.reconnect_wait = 3600.0
		scene._load_model(0)
		scene._apply_state("talking")
		scene._arm_speech([
			{"t": 0.10, "d": 0.50, "w": "Раз"},
			{"t": 2.00, "d": 0.50, "w": "Два"},
		])
		return false
	if frames > 3:
		var t := float(Time.get_ticks_usec() - scene.speech_t0) / 1000000.0
		if t > 0.05 and t < 0.55:
			# Речь идёт: рот обязан открываться.
			speech_max = maxf(speech_max, _openness())
		elif t > 0.80 and t < 1.90:
			# Пауза: рот должен быть закрыт.
			gap_max = maxf(gap_max, _openness())
	if frames >= 200:
		print("РЕЧЬ  максимум открытия: %.3f (должен быть > 0,3)" % speech_max)
		print("ПАУЗА максимум открытия: %.3f (должен быть ~0)" % gap_max)
		print("ИТОГ: %s" % ("ок" if gap_max < 0.15 and speech_max > 0.3 else "ЕСТЬ АРТИКУЛЯЦИЯ В ПАУЗЕ"))
		return true
	return false
