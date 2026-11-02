extends SceneTree

var scene: Node
var frames := 0
var modes_seen := {}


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
		var model := 4
		if OS.get_cmdline_user_args().has("vrm"):
			model = 3
		scene.ws.close()
		scene.reconnect_wait = 3600.0
		scene._load_model(model)
		print("MODEL %d face_idx=%d visemes=%d sk=%s head=%d eyeL=%d eyeR=%d spine=%d" % [
			model + 1, scene.face_idx.size(), scene.viseme_shapes.size(), scene.face_sk != null,
			scene.head_bone, scene.eye_l, scene.eye_r, scene.spine_bone])
		print("CAM pos=%s range=[%.2f..%.2f] step=%.2f" % [
			scene.camera.position, scene.cam_min, scene.cam_max, scene.cam_step])
		if model == 4:
			var hy: float = scene.face_sk.get_bone_global_pose(scene.head_bone).origin.y
			if absf(scene.camera.position.y - (hy + 0.05)) > 0.001 \
					or absf(scene.camera.position.z - scene.PORTRAIT_DIST) > 0.001 \
					or scene.cam_min > 0.31:
				print("CAM FAIL")
				quit(1)
				return true
			print("CAM OK")
			var ul: int = scene.face_sk.find_bone("Bip01 L UpperArm")
			var ll: int = scene.face_sk.find_bone("Bip01 L Forearm")
			if ul < 0 or ll < 0:
				print("ARMS FAIL (no bones)")
				quit(1)
				return true
			var up: Vector3 = scene.face_sk.get_bone_global_pose(ul).origin
			var lp: Vector3 = scene.face_sk.get_bone_global_pose(ll).origin
			var adir: Vector3 = (lp - up).normalized()
			if adir.y > -0.85 or absf(adir.x) > 0.25:
				print("ARMS FAIL dir=%s" % adir)
				quit(1)
				return true
			print("ARMS OK L=%s" % adir)
		var e0: float = scene.key_light.light_energy / 1.4
		var e1: float = scene.fill_light.light_energy / 0.55
		var ea: float = scene.world_env.environment.ambient_light_energy / 1.1
		if absf(e0 - scene.light_scale) > 0.01 or absf(e1 - scene.light_scale) > 0.01 \
				or absf(ea - scene.light_scale) > 0.01:
			print("LIGHT FAIL")
			quit(1)
			return true
		print("LIGHT scale=%.2f OK" % scene.light_scale)
		scene.settings_writes = false
		scene.fade_seconds = 0.15
		scene.autohide_delay = 0.05
		if scene.ui_mode != "dialog" or scene.win_alpha != 0.0:
			print("VIS FAIL start mode=%s alpha=%.2f" % [scene.ui_mode, scene.win_alpha])
			quit(1)
			return true
		print("VIS start OK")
		scene._apply_state("talking")
		scene.gaze_wait = 0.5
	if frames == 30:
		if scene.win_alpha < 0.99:
			print("VIS FAIL fade-in alpha=%.2f" % scene.win_alpha)
			quit(1)
			return true
		print("VIS fade-in OK")
		scene._set_win_visible(false)
	if frames == 60:
		if scene.win_alpha > 0.01:
			print("VIS FAIL fade-out alpha=%.2f" % scene.win_alpha)
			quit(1)
			return true
		print("VIS fade-out OK")
		scene.set_ui_mode("manual")
	if frames == 90:
		if scene.win_alpha < 0.99 or scene.ui_mode != "manual":
			print("VIS FAIL manual alpha=%.2f mode=%s" % [scene.win_alpha, scene.ui_mode])
			quit(1)
			return true
		print("VIS manual OK")
		scene.set_ui_mode("dialog")
	if frames == 120:
		if scene.win_alpha > 0.01:
			print("VIS FAIL dialog-hide alpha=%.2f" % scene.win_alpha)
			quit(1)
			return true
		print("VIS dialog-hide OK")
		scene._set_win_visible(true)
		scene._apply_state("idle")
	if frames == 150:
		if scene.win_alpha > 0.01 or scene.win_visible:
			print("VIS FAIL autohide alpha=%.2f vis=%s" % [scene.win_alpha, scene.win_visible])
			quit(1)
			return true
		print("VIS autohide OK")
		scene._apply_state("talking")
	if frames == 180:
		if scene.win_alpha < 0.99:
			print("VIS FAIL restore alpha=%.2f" % scene.win_alpha)
			quit(1)
			return true
		print("VIS restore OK")
		scene._handle_command({"type": "command", "command": "drag", "on": true})
		if not scene.drag_mode:
			print("VIS FAIL drag-on")
			quit(1)
			return true
		scene._set_win_visible(false)
	if frames == 210:
		if scene.win_alpha < 0.99 or scene.win_visible:
			print("VIS FAIL drag-hold alpha=%.2f vis=%s" % [scene.win_alpha, scene.win_visible])
			quit(1)
			return true
		print("VIS drag-hold OK")
		scene._handle_command({"type": "command", "command": "drag", "on": false})
		if scene.drag_mode:
			print("VIS FAIL drag-off")
			quit(1)
			return true
	if frames == 240:
		if scene.win_alpha > 0.01:
			print("VIS FAIL drag-release alpha=%.2f" % scene.win_alpha)
			quit(1)
			return true
		print("VIS drag-release OK")
	if frames > 3 and frames <= 243:
		modes_seen[scene.gaze_mode] = true
	if frames == 243:
		var sk: Skeleton3D = scene.face_sk
		print("talking: modes=%s" % [modes_seen.keys()])
		if scene.face_sk != null and scene.eye_l >= 0:
			print("talking: eyeL_euler=%s head_euler=%s" % [
				sk.get_bone_global_pose(scene.eye_l).basis.get_euler(),
				sk.get_bone_global_pose(scene.head_bone).basis.get_euler()])
		var vis := 0.0
		for i in scene.viseme_shapes.size():
			vis = maxf(vis, scene.face_mesh.get_blend_shape_value(scene.viseme_shapes[i]))
		var smile := 0.0
		if scene.face_idx.has("mouth_smile_l"):
			smile = scene.face_mesh.get_blend_shape_value(scene.face_idx["mouth_smile_l"])
		print("talking: viseme_max=%.2f smile=%.2f" % [vis, smile])
		scene._apply_state("error")
	if frames == 363:
		if scene.face_idx.is_empty():
			print("MODEL OK (no face features, guards passed)")
		else:
			print("error: frown=%.2f brow=%.2f viseme_max=%.2f" % [
				scene.face_mesh.get_blend_shape_value(scene.face_idx["mouth_frown_l"]),
				scene.face_mesh.get_blend_shape_value(scene.face_idx["brow_inner_up"]),
				_viseme_max()])
		print("DONE")
		return true
	return false


func _viseme_max() -> float:
	var m := 0.0
	for i in scene.viseme_shapes.size():
		m = maxf(m, scene.face_mesh.get_blend_shape_value(scene.viseme_shapes[i]))
	return m
