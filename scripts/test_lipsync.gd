extends SceneTree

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
		scene._load_model(4)
		scene._apply_state("talking")
		scene._arm_speech([
			{"t": 0.1, "d": 0.55, "w": "Привет"},
			{"t": 0.887, "d": 0.237, "w": "я"},
			{"t": 1.125, "d": 0.55, "w": "Кара"},
		])
		print("armed: words=%d total=%.3f" % [scene.speech_words.size(), scene.speech_total])
	if frames in [15, 27, 51, 75, 123, 135]:
		var mesh: MeshInstance3D = scene.face_mesh
		var pp := mesh.get_blend_shape_value(scene.viseme_shapes[1])
		var ff := mesh.get_blend_shape_value(scene.viseme_shapes[2])
		var kk := mesh.get_blend_shape_value(scene.viseme_shapes[5])
		var mx := 0.0
		for i in scene.viseme_shapes.size():
			mx = maxf(mx, mesh.get_blend_shape_value(scene.viseme_shapes[i]))
		print("f%d t=%.2f PP=%.2f FF=%.2f KK=%.2f max=%.2f active=%s word=%d" % [
			frames, float(Time.get_ticks_usec() - scene.speech_t0) / 1000000.0,
			pp, ff, kk, mx, scene.speech_active, scene.word_cur])
	if frames >= 135:
		print("DONE")
		return true
	return false
