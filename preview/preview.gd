extends Node3D

const MODELS: Array[String] = [
	"res://assets/models/candidates/rocketbox/Female_Adult_01_facial.fbx",
]
const TITLES: Array[String] = [
	"RocketBox F01 — MIT · 175 морфов: 52 ARKit + 15 визем, кости глаз LEye/REye",
]
const PORTRAIT_MODEL := 0
const PORTRAIT_DIST := 0.28
const CAM_DEFAULT := Vector3(0.0, 1.45, 2.7)
const CAM_RANGES: Array[Vector3] = [
	Vector3(0.26, 2.7, 0.10),
]
const HEAD_BONES: Array[String] = ["Head", "mixamorig:Head", "J_Bip_C_Head", "Bip01 Head"]
const CHEST_BONES: Array[String] = ["Bip01 Spine2", "Spine2", "mixamorig:Spine2", "J_Bip_C_Spine2", "Bip01 Spine1", "Spine1"]
const HINT := "\nG — андроид-стиль · -/= — бледность · [/] — яркость · M — режим · H — скрыть · %s — диалог · Ctrl+Alt+тащи — переместить · Ctrl+Alt+колесо — зум · B — подложка · Esc — выход · %s — экран · %s — буфер"
const ANDROID_SHADER := preload("res://preview/android_skin.gdshader")
const ANDROID_ALPHA_SHADER := preload("res://preview/android_skin_alpha.gdshader")
const BRIDGE_URL := "ws://127.0.0.1:9876"
const SETTINGS_PATH := "res://preview/settings.cfg"
const VRM_SHAPES := {
	"blink": 13,
	"blink_l": 15,
	"blink_r": 14,
	"a": 37,
	"i": 38,
	"u": 39,
	"e": 40,
	"o": 41,
	"joy": 3,
	"angry": 1,
	"sorrow": 4,
	"fun": 2,
	"surprised": 5,
}
const STATE_COLORS := {
	"idle": Color(0.1, 0.35, 1.0),
	"listening": Color(0.15, 1.0, 0.8),
	"thinking": Color(1.0, 0.62, 0.05),
	"talking": Color(0.62, 0.3, 1.0),
	"seeing": Color(0.0, 0.85, 1.0),
	"searching": Color(0.75, 1.0, 0.0),
	"error": Color(1.0, 0.12, 0.12),
}
const FACE_NAMES := {
	"brow_down_l": "blendShape1.AK_01_BrowDownLeft",
	"brow_down_r": "blendShape1.AK_02_BrowDownRight",
	"brow_inner_up": "blendShape1.AK_03_BrowInnerUp",
	"eye_wide_l": "blendShape1.AK_21_EyeWideLeft",
	"eye_wide_r": "blendShape1.AK_22_EyeWideRight",
	"mouth_frown_l": "blendShape1.AK_30_MouthFrownLeft",
	"mouth_frown_r": "blendShape1.AK_31_MouthFrownRight",
	"mouth_smile_l": "blendShape1.AK_44_MouthSmileLeft",
	"mouth_smile_r": "blendShape1.AK_45_MouthSmileRight",
}
const VISEME_NAMES: Array[String] = [
	"blendShape1.AA_VI_00_Sil",
	"blendShape1.AA_VI_01_PP",
	"blendShape1.AA_VI_02_FF",
	"blendShape1.AA_VI_03_TH",
	"blendShape1.AA_VI_04_DD",
	"blendShape1.AA_VI_05_KK",
	"blendShape1.AA_VI_06_CH",
	"blendShape1.AA_VI_07_SS",
	"blendShape1.AA_VI_08_nn",
	"blendShape1.AA_VI_09_RR",
	"blendShape1.AA_VI_10_aa",
	"blendShape1.AA_VI_11_E",
	"blendShape1.AA_VI_12_I",
	"blendShape1.AA_VI_13_O",
	"blendShape1.AA_VI_14_U",
]
const LETTER_VISEME := {
	"а": 10, "я": 10, "о": 13, "ё": 13, "у": 14, "ю": 14, "э": 11, "е": 11, "ы": 12, "и": 12, "й": 12,
	"м": 1, "б": 1, "п": 1, "в": 2, "ф": 2, "н": 4, "л": 4, "д": 4, "т": 4,
	"с": 7, "з": 7, "ц": 7, "ш": 6, "ж": 6, "щ": 6, "ч": 6, "к": 5, "г": 5, "х": 5, "р": 9,
	"a": 10, "o": 13, "u": 14, "e": 11, "i": 12, "m": 1, "b": 1, "p": 1, "v": 2, "f": 2,
	"n": 4, "l": 4, "d": 4, "t": 4, "s": 7, "z": 7, "c": 7, "k": 5, "g": 5, "h": 5, "r": 9,
}

@onready var avatar_root: Node3D = $AvatarRoot
@onready var camera: Camera3D = $Camera3D
@onready var hint: Label = $UI/Hint
@onready var backdrop: ColorRect = $UI/Backdrop
@onready var key_light: DirectionalLight3D = $KeyLight
@onready var fill_light: DirectionalLight3D = $FillLight
@onready var rim_light: DirectionalLight3D = $RimLight
@onready var world_env: WorldEnvironment = $WorldEnvironment

var avatar: Node3D
var chat_key := "c"
var see_hotkey := "f10"
var clip_hotkey := "f8"
var bob_time := 0.0
var android_mode := true
var pale_mix := 0.0
var light_scale := 0.36
var surface_cache: Array = []
var led_ring: MeshInstance3D
var led_mat: StandardMaterial3D
var face_mesh: MeshInstance3D
var blink_shape := -1
var blink_shape2 := -1
var blink_time := -1.0
var blink_double := false
var blink_wait := 3.0
var state_color := Color(0.1, 0.35, 1.0)
var white_tex: ImageTexture
var title_text := ""
var ws := WebSocketPeer.new()
var reconnect_wait := 0.0
var conn_wait := 0.0
var ui_mode := "dialog"
var win_visible := false
var win_alpha := 0.0
var fade_seconds := 1.0
var autohide_delay := 4.0
var autohide_wait := -1.0
var drag_active := false
var drag_off := Vector2i.ZERO
var drag_mode := false
var pinned := false
var hint_shown := false
var saved_model := 0
var fade_mats: Dictionary = {}
var settings_writes := true
var bridge_state := "idle"
var bridge_online := false
var face_sk: Skeleton3D
var head_bone := -1
var eye_l := -1
var eye_r := -1
var spine_bone := -1
var face_idx := {}
var viseme_shapes: Array[int] = []
var gaze_mode := "camera"
var gaze_wait := 2.0
var gaze_off := Vector2.ZERO
var gaze_cur := Vector3(0, 0, 1)
var gaze_head := Vector3(0, 0, 1)
var gaze_init := false
var saccade_wait := 0.0
var saccade_off := Vector2.ZERO
var viseme_idx := -1
var viseme_amp := 0.0
var viseme_wait := 0.0
var emot_cur := {}
var emot_tgt := {}
var speech_words: Array = []
var speech_t0 := 0
var speech_total := 0.0
var speech_active := false
var word_cur := 0
var model_index := 2
var cam_min := 1.0
var cam_max := 5.5
var cam_step := 0.25
var chat_win: Window
var chat_log: RichTextLabel
var chat_input: TextEdit
var chat_attach: Button
var chat_voice: CheckButton
var chat_send_btn: Button
var chat_files := PackedStringArray()
var chat_pending := false
var chat_placed := false
var chat_unlock_at := 0

const CHAT_PANEL_BG := Color(0.13, 0.14, 0.18)
const CHAT_INPUT_BG := Color(0.19, 0.2, 0.25)
const CHAT_MAX_FILES := 8
const CHAT_TIMEOUT_MS := 180_000

func _ready() -> void:
	var img := Image.create(1, 1, false, Image.FORMAT_RGBA8)
	img.fill(Color.WHITE)
	white_tex = ImageTexture.create_from_image(img)
	DisplayServer.window_set_size(Vector2i(600, 900))
	get_window().move_to_center()
	_load_settings()
	_apply_light_scale()
	_setup_glow()
	DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_ALWAYS_ON_TOP, true)
	win_visible = ui_mode == "manual"
	win_alpha = 1.0 if win_visible else 0.0
	_apply_passthrough(win_visible)
	ws.connect_to_url(BRIDGE_URL)
	_load_model(saved_model)

func _exit_tree() -> void:
	_save_settings()

func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo:
		var ev := event as InputEventKey
		var chat_code := _letter_key(chat_key)
		if chat_code != KEY_NONE and (ev.keycode == chat_code or ev.physical_keycode == chat_code):
			_chat_toggle()
		else:
			match ev.keycode:
				KEY_B:
					backdrop.visible = not backdrop.visible
				KEY_G:
					android_mode = not android_mode
					_refresh_look()
				KEY_MINUS:
					pale_mix = maxf(pale_mix - 0.05, 0.0)
					_refresh_look()
					_save_settings()
					_update_hint()
				KEY_EQUAL:
					pale_mix = minf(pale_mix + 0.05, 1.0)
					_refresh_look()
					_save_settings()
					_update_hint()
				KEY_BRACKETLEFT:
					light_scale = maxf(light_scale - 0.08, 0.25)
					_apply_light_scale()
					_save_settings()
				KEY_BRACKETRIGHT:
					light_scale = minf(light_scale + 0.08, 1.2)
					_apply_light_scale()
					_save_settings()
				KEY_M:
					set_ui_mode("manual" if ui_mode == "dialog" else "dialog")
				KEY_H:
					if ui_mode == "manual":
						_set_win_visible(not win_visible)
						_update_hint()
				KEY_F1:
					hint_shown = not hint_shown
					_update_hint()
				KEY_ESCAPE:
					if chat_win != null and chat_win.visible:
						_chat_hide()
					else:
						get_tree().quit()
	elif event is InputEventMouseButton and drag_mode:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			if mb.pressed:
				drag_active = true
				drag_off = DisplayServer.mouse_get_position() - DisplayServer.window_get_position()
			elif drag_active:
				drag_active = false
				_save_settings()
		elif mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_UP:
			camera.position.z = maxf(camera.position.z - cam_step, cam_min)
		elif mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			camera.position.z = minf(camera.position.z + cam_step, cam_max)
	elif event is InputEventMouseMotion and drag_active:
		DisplayServer.window_set_position(DisplayServer.mouse_get_position() - drag_off)

func _process(delta: float) -> void:
	bob_time += delta
	avatar_root.position.y = sin(bob_time * 1.3) * 0.005 + sin(bob_time * 0.9 + 1.7) * 0.002
	_poll_bridge(delta)
	_update_window_fade(delta)
	_animate_led()
	_animate_face(delta)
	_animate_mouth(delta)
	_animate_emotion(delta)
	_animate_gaze(delta)
	_animate_breath(delta)
	if chat_pending and chat_unlock_at > 0 and Time.get_ticks_msec() > chat_unlock_at:
		_chat_unlock()
		_chat_append("[color=#8b93a2][i]Ядро не ответило — проверь, что Kara core запущен.[/i][/color]")

func _load_model(index: int) -> void:
	if is_instance_valid(avatar):
		avatar.queue_free()
	avatar = null
	led_ring = null
	led_mat = null
	face_mesh = null
	blink_shape = -1
	blink_shape2 = -1
	blink_time = -1.0
	surface_cache.clear()
	var packed: PackedScene = load(MODELS[index])
	if packed == null:
		push_error("Не удалось загрузить: " + MODELS[index])
		return
	model_index = index
	avatar = packed.instantiate() as Node3D
	avatar_root.add_child(avatar)
	_normalize(avatar)
	_build_surface_cache(avatar)
	_refresh_look()
	_attach_led(avatar)
	_collect_fade_materials()
	_find_face_mesh(avatar)
	_setup_face(avatar)
	_relax_arms()
	_apply_camera(index)
	_apply_window_alpha()
	gaze_mode = "camera"
	gaze_wait = randf_range(2.0, 6.0)
	gaze_init = false
	avatar_root.rotation.y = 0.0
	title_text = TITLES[index]
	_update_hint()

func _apply_camera(index: int) -> void:
	var rng := CAM_RANGES[index]
	cam_min = rng.x
	cam_max = rng.y
	cam_step = rng.z
	camera.rotation = Vector3.ZERO
	if index == PORTRAIT_MODEL:
		var head_y := 1.58
		if face_sk != null and head_bone >= 0:
			head_y = face_sk.get_bone_global_pose(head_bone).origin.y
		camera.position = Vector3(0.0, head_y + 0.05, PORTRAIT_DIST)
	else:
		camera.position = CAM_DEFAULT

func _apply_light_scale() -> void:
	key_light.light_energy = 1.4 * light_scale
	fill_light.light_energy = 0.55 * light_scale
	rim_light.light_energy = 0.9 * light_scale
	world_env.environment.ambient_light_energy = 1.1 * light_scale
	_update_hint()

func _setup_glow() -> void:
	var env := world_env.environment
	if env == null:
		return
	env.glow_enabled = true
	env.glow_intensity = 1.1
	env.glow_bloom = 0.12
	env.glow_hdr_threshold = 0.85
	env.glow_blend_mode = Environment.GLOW_BLEND_MODE_ADDITIVE

func _load_settings() -> void:
	var cfg := ConfigFile.new()
	if cfg.load(SETTINGS_PATH) != OK:
		return
	light_scale = clampf(float(cfg.get_value("view", "light_scale", light_scale)), 0.25, 1.2)
	pale_mix = clampf(float(cfg.get_value("view", "pale_mix", pale_mix)), 0.0, 1.0)
	if str(cfg.get_value("view", "ui_mode", ui_mode)) == "manual":
		ui_mode = "manual"
	var m := int(cfg.get_value("view", "model", saved_model))
	if m >= 0 and m < MODELS.size():
		saved_model = m
	if cfg.has_section_key("view", "window_pos"):
		_place_window(cfg.get_value("view", "window_pos", Vector2.ZERO))

func _save_settings() -> void:
	if not settings_writes:
		return
	var cfg := ConfigFile.new()
	cfg.load(SETTINGS_PATH)
	cfg.set_value("view", "light_scale", light_scale)
	cfg.set_value("view", "pale_mix", pale_mix)
	cfg.set_value("view", "ui_mode", ui_mode)
	cfg.set_value("view", "model", model_index)
	cfg.set_value("view", "window_pos", Vector2(DisplayServer.window_get_position()))
	cfg.save(SETTINGS_PATH)

func _place_window(pos: Vector2) -> void:
	if DisplayServer.get_screen_count() == 0:
		return
	var size := Vector2(DisplayServer.window_get_size())
	var target := 0
	for i in DisplayServer.get_screen_count():
		var rr := DisplayServer.screen_get_usable_rect(i)
		if rr.has_point(pos + size * 0.5):
			target = i
			break
	var bounds := DisplayServer.screen_get_usable_rect(target)
	var clamped := Vector2(
		clampf(pos.x, bounds.position.x - size.x + 140.0, bounds.end.x - 140.0),
		clampf(pos.y, bounds.position.y, bounds.end.y - 140.0)
	)
	DisplayServer.window_set_position(Vector2i(clamped))

func _set_fade_alpha(m: Material, a: float) -> void:
	if m is ShaderMaterial:
		var sm := m as ShaderMaterial
		var fa := a
		if sm.shader == ANDROID_ALPHA_SHADER:
			fa = pow(a, 1.5)
		sm.set_shader_parameter("fade_alpha", fa)
	elif m is StandardMaterial3D:
		(m as StandardMaterial3D).albedo_color.a = a

func _collect_fade_materials() -> void:
	fade_mats.clear()
	if avatar == null:
		return
	for mi: MeshInstance3D in avatar.find_children("*", "MeshInstance3D", true, false):
		var mesh := mi.mesh
		if mesh == null:
			continue
		for s in mesh.get_surface_count():
			var m := mi.get_active_material(s)
			if m != null and not fade_mats.has(m):
				fade_mats[m] = true
				_set_fade_alpha(m, win_alpha)

func _set_win_visible(v: bool) -> void:
	if win_visible == v:
		return
	win_visible = v
	if not v:
		autohide_wait = -1.0

func set_ui_mode(mode: String) -> void:
	if mode != "manual":
		mode = "dialog"
	if ui_mode == mode:
		return
	ui_mode = mode
	autohide_wait = -1.0
	_set_win_visible(mode == "manual")
	_save_settings()
	_update_hint()

func _update_window_fade(delta: float) -> void:
	if autohide_wait >= 0.0:
		autohide_wait -= delta
		if autohide_wait <= 0.0:
			autohide_wait = -1.0
			if ui_mode == "dialog":
				_set_win_visible(false)
				_update_hint()
	var target := 1.0 if (win_visible or pinned or drag_mode) else 0.0
	if win_alpha != target:
		var was := win_alpha
		win_alpha = move_toward(win_alpha, target, delta / maxf(fade_seconds, 0.05))
		if (was <= 0.0) != (win_alpha <= 0.0):
			_apply_passthrough(win_alpha > 0.0)
		_apply_window_alpha()

func _apply_window_alpha() -> void:
	var vis := win_alpha > 0.001
	hint.modulate.a = win_alpha
	hint.visible = vis
	backdrop.modulate.a = win_alpha
	if avatar != null:
		avatar.visible = vis
	for m: Variant in fade_mats.keys():
		_set_fade_alpha(m as Material, win_alpha)

func _apply_passthrough(block: bool) -> void:
	if block:
		DisplayServer.window_set_mouse_passthrough(PackedVector2Array())
	else:
		DisplayServer.window_set_mouse_passthrough(PackedVector2Array([Vector2(-100, -100), Vector2(-98, -100), Vector2(-100, -98)]))

func _set_drag_mode(on: bool) -> void:
	if drag_mode == on:
		return
	drag_mode = on
	if on:
		_apply_passthrough(true)
	else:
		_apply_passthrough(win_visible or pinned)

func _relax_arms() -> void:
	if face_sk == null:
		return
	for side: String in ["L", "R"]:
		var upper := face_sk.find_bone("Bip01 " + side + " UpperArm")
		if upper < 0:
			continue
		var fore := face_sk.find_bone("Bip01 " + side + " Forearm")
		var hand := face_sk.find_bone("Bip01 " + side + " Hand")
		var out := 1.0 if side == "L" else -1.0
		var elbow := fore if fore >= 0 else hand
		if elbow >= 0:
			_align_bone(upper, elbow, Vector3(out * 0.10, -1.0, 0.02))
		if fore >= 0 and hand >= 0:
			_align_bone(fore, hand, Vector3(out * 0.04, -1.0, 0.12))

func _align_bone(bone: int, ref_bone: int, target_dir: Vector3) -> void:
	var gp := face_sk.get_bone_global_pose(bone)
	var dir := face_sk.get_bone_global_pose(ref_bone).origin - gp.origin
	if dir.length() < 0.001:
		return
	var q := Quaternion(dir.normalized(), target_dir.normalized())
	var parent := face_sk.get_bone_parent(bone)
	var q_p := Quaternion.IDENTITY
	if parent >= 0:
		q_p = face_sk.get_bone_global_pose(parent).basis.get_rotation_quaternion()
	face_sk.set_bone_pose_rotation(bone, q_p.inverse() * (q * gp.basis.get_rotation_quaternion()))

func _normalize(node: Node3D) -> void:
	var box := _combined_aabb(node)
	if box.size.y <= 0.001:
		return
	var s := 1.75 / box.size.y
	node.scale = Vector3.ONE * s
	var center := box.get_center()
	node.position = Vector3(-center.x * s, -box.position.y * s, -center.z * s)

func _combined_aabb(root_node: Node3D) -> AABB:
	var inv := root_node.global_transform.affine_inverse()
	var result := AABB()
	var first := true
	for mi: MeshInstance3D in root_node.find_children("*", "MeshInstance3D", true, false):
		var box: AABB = inv * mi.global_transform * mi.mesh.get_aabb()
		if first:
			result = box
			first = false
		else:
			result = box.merge(result)
	for sk: Skeleton3D in root_node.find_children("*", "Skeleton3D", true, false):
		var sk_inv := inv * sk.global_transform
		for i in sk.get_bone_count():
			var pos: Vector3 = sk_inv * sk.get_bone_global_pose(i).origin
			var point := AABB(pos - Vector3.ONE * 0.01, Vector3.ONE * 0.02)
			if first:
				result = point
				first = false
			else:
				result = point.merge(result)
	return result

func _build_surface_cache(root_node: Node3D) -> void:
	for mi: MeshInstance3D in root_node.find_children("*", "MeshInstance3D", true, false):
		var mesh := mi.mesh
		if mesh == null:
			continue
		for s in mesh.get_surface_count():
			var src := mi.get_active_material(s)
			if src is StandardMaterial3D:
				var src_std := src as StandardMaterial3D
				var tex: Texture2D = src_std.albedo_texture
				var opacity_mask := tex != null and tex.resource_path.to_lower().contains("opacity")
				var use_alpha := src_std.transparency != BaseMaterial3D.TRANSPARENCY_DISABLED or opacity_mask
				var sm := ShaderMaterial.new()
				sm.shader = ANDROID_ALPHA_SHADER if use_alpha else ANDROID_SHADER
				sm.set_shader_parameter("base_tex", tex if tex != null else white_tex)
				sm.set_shader_parameter("base_tint", src_std.albedo_color)
				sm.set_shader_parameter("pale_mix", pale_mix)
				surface_cache.append([mi, s, sm])

func _find_face_mesh(root_node: Node3D) -> void:
	for mi: MeshInstance3D in root_node.find_children("*", "MeshInstance3D", true, false):
		var mesh := mi.mesh as ArrayMesh
		if mesh == null or mesh.get_blend_shape_count() <= int(VRM_SHAPES["o"]):
			continue
		face_mesh = mi
		blink_shape = int(VRM_SHAPES["blink"])
		blink_shape2 = -1
		for i in mesh.get_blend_shape_count():
			var n: String = mesh.get_blend_shape_name(i)
			if n == "blendShape1.AK_09_EyeBlinkLeft":
				blink_shape = i
			elif n == "blendShape1.AK_10_EyeBlinkRight":
				blink_shape2 = i
		return

func _setup_face(root_node: Node3D) -> void:
	face_sk = null
	head_bone = -1
	eye_l = -1
	eye_r = -1
	spine_bone = -1
	face_idx.clear()
	viseme_shapes.clear()
	emot_cur.clear()
	emot_tgt.clear()
	viseme_idx = -1
	if face_mesh == null:
		return
	var cands := root_node.find_children("*", "Skeleton3D", true, false)
	if cands.size() == 0:
		return
	face_sk = cands[0] as Skeleton3D
	head_bone = face_sk.find_bone("Bip01 Head")
	eye_l = face_sk.find_bone("Bip01 LEye")
	eye_r = face_sk.find_bone("Bip01 REye")
	spine_bone = face_sk.find_bone("Bip01 Spine1")
	if spine_bone < 0:
		spine_bone = face_sk.find_bone("Bip01 Spine")
	var mesh := face_mesh.mesh as ArrayMesh
	for key: String in FACE_NAMES:
		for i in mesh.get_blend_shape_count():
			if mesh.get_blend_shape_name(i) == FACE_NAMES[key]:
				face_idx[key] = i
				break
	for v: String in VISEME_NAMES:
		for i in mesh.get_blend_shape_count():
			if mesh.get_blend_shape_name(i) == v:
				viseme_shapes.append(i)
				break
	_pick_emotions()

func _pick_emotions() -> void:
	for key: String in FACE_NAMES:
		emot_tgt[key] = 0.0
	match bridge_state:
		"idle":
			emot_tgt["mouth_smile_l"] = 0.06
			emot_tgt["mouth_smile_r"] = 0.06
		"listening":
			emot_tgt["eye_wide_l"] = 0.25
			emot_tgt["eye_wide_r"] = 0.25
			emot_tgt["brow_inner_up"] = 0.2
		"thinking":
			emot_tgt["brow_down_l"] = 0.3
			emot_tgt["brow_down_r"] = 0.3
		"talking":
			emot_tgt["mouth_smile_l"] = 0.18
			emot_tgt["mouth_smile_r"] = 0.18
			emot_tgt["brow_inner_up"] = 0.08
		"seeing":
			emot_tgt["eye_wide_l"] = 0.4
			emot_tgt["eye_wide_r"] = 0.4
			emot_tgt["brow_inner_up"] = 0.35
		"searching":
			emot_tgt["eye_wide_l"] = 0.25
			emot_tgt["eye_wide_r"] = 0.25
			emot_tgt["brow_inner_up"] = 0.15
		"error":
			emot_tgt["brow_down_l"] = 0.35
			emot_tgt["brow_down_r"] = 0.35
			emot_tgt["brow_inner_up"] = 0.3
			emot_tgt["mouth_frown_l"] = 0.3
			emot_tgt["mouth_frown_r"] = 0.3
	for key: String in emot_tgt:
		if not emot_cur.has(key):
			emot_cur[key] = 0.0

func _arm_speech(words: Array) -> void:
	speech_words.clear()
	for item: Variant in words:
		if item is Dictionary:
			speech_words.append({
				"t": float(item.get("t", 0.0)),
				"d": float(item.get("d", 0.0)),
				"w": str(item.get("w", "")),
			})
	if speech_words.is_empty():
		return
	speech_words.sort_custom(func(a, b): return float(a["t"]) < float(b["t"]))
	var last: Dictionary = speech_words[speech_words.size() - 1]
	speech_total = float(last["t"]) + float(last["d"])
	speech_t0 = Time.get_ticks_usec()
	word_cur = 0
	speech_active = true

func _letter_viseme(ch: String) -> int:
	if LETTER_VISEME.has(ch):
		return int(LETTER_VISEME[ch])
	return 0

func _animate_mouth(delta: float) -> void:
	if face_mesh == null or viseme_shapes.is_empty():
		return
	var slot := 0
	var amp := 0.0
	var talking := bridge_state == "talking"
	if speech_active and talking:
		var elapsed := float(Time.get_ticks_usec() - speech_t0) / 1000000.0
		while word_cur + 1 < speech_words.size() and float(speech_words[word_cur + 1]["t"]) <= elapsed:
			word_cur += 1
		if elapsed >= speech_total + 0.3:
			speech_active = false
		elif elapsed >= float(speech_words[0]["t"]) and elapsed < speech_total:
			var w: Dictionary = speech_words[word_cur]
			var wend := float(w["t"]) + float(w["d"])
			if elapsed < wend:
				var letters := str(w["w"])
				if letters.length() > 0:
					var local := (elapsed - float(w["t"])) / maxf(float(w["d"]), 0.001)
					var li := clampi(int(local * letters.length()), 0, letters.length() - 1)
					slot = _letter_viseme(letters[li].to_lower())
					amp = 0.85 if slot >= 10 else 0.55
					if slot == 1:
						amp = 0.4
	elif talking:
		viseme_wait -= delta
		if viseme_wait <= 0.0:
			viseme_wait = randf_range(0.09, 0.16)
			viseme_idx = viseme_shapes[randi() % viseme_shapes.size()]
			viseme_amp = randf_range(0.45, 1.0)
		if viseme_idx >= 0:
			for i in viseme_shapes.size():
				if viseme_shapes[i] == viseme_idx:
					slot = i
					amp = viseme_amp
	else:
		viseme_idx = -1
	var k := 1.0 - exp(-14.0 * delta)
	for i in viseme_shapes.size():
		var tgt := amp if i == slot else 0.0
		var cur := face_mesh.get_blend_shape_value(viseme_shapes[i])
		face_mesh.set_blend_shape_value(viseme_shapes[i], lerpf(cur, tgt, k))

func _animate_emotion(delta: float) -> void:
	if face_mesh == null or face_idx.is_empty():
		return
	var k := 1.0 - exp(-4.0 * delta)
	for key: String in face_idx:
		var idx := int(face_idx[key])
		var cur := face_mesh.get_blend_shape_value(idx)
		var tgt := float(emot_tgt.get(key, 0.0))
		face_mesh.set_blend_shape_value(idx, lerpf(cur, tgt, k))

func _animate_gaze(delta: float) -> void:
	if face_sk == null or head_bone < 0 or eye_l < 0:
		return
	gaze_wait -= delta
	saccade_wait -= delta
	if saccade_wait <= 0.0:
		saccade_wait = randf_range(0.15, 0.45)
		saccade_off = Vector2(randf_range(-1.6, 1.6), randf_range(-1.0, 1.0))
	var head_pos := face_sk.get_bone_global_pose(head_bone).origin
	var base := (camera.position - head_pos).normalized()
	if not gaze_init:
		gaze_init = true
		gaze_cur = base
		gaze_head = base
	if gaze_wait <= 0.0:
		_pick_gaze_target()
	var want := base
	match gaze_mode:
		"cursor":
			var hit := _cursor_direction(head_pos)
			if hit != Vector3.ZERO:
				want = hit
		"away":
			want = base.rotated(Vector3.UP, deg_to_rad(gaze_off.x))
			var paxis := base.cross(Vector3.UP)
			if paxis.length() > 0.01:
				want = want.rotated(paxis.normalized(), deg_to_rad(gaze_off.y))
			want = want.normalized()
	var ang := want.angle_to(base)
	if ang > deg_to_rad(40.0):
		want = base.slerp(want, deg_to_rad(40.0) / ang).normalized()
	var jitter_axis := base.cross(Vector3.UP)
	if jitter_axis.length() > 0.01:
		jitter_axis = jitter_axis.normalized()
	else:
		jitter_axis = Vector3(1, 0, 0)
	want = want.rotated(Vector3.UP, deg_to_rad(saccade_off.x)).rotated(jitter_axis, deg_to_rad(saccade_off.y)).normalized()
	gaze_cur = gaze_cur.slerp(want, 1.0 - exp(-16.0 * delta)).normalized()
	gaze_head = gaze_head.slerp(want, 1.0 - exp(-3.5 * delta)).normalized()
	var nod := deg_to_rad(sin(bob_time * 4.0)) * 1.2 if bridge_state == "talking" else 0.0
	var q_head := _gaze_delta_q(base, gaze_head, 0.55, 0.45, nod)
	_apply_bone_delta(head_bone, q_head)
	var q_eyes := _gaze_delta_q(base, gaze_cur, 1.0, 1.0, 0.0)
	_apply_bone_delta(eye_l, q_eyes)
	_apply_bone_delta(eye_r, q_eyes)

func _pick_gaze_target() -> void:
	var r := randf()
	match gaze_mode:
		"camera":
			if r < 0.45:
				gaze_mode = "cursor"
				gaze_wait = randf_range(3.0, 8.0)
			else:
				gaze_mode = "away"
				gaze_wait = randf_range(1.0, 3.0)
				gaze_off = _random_away()
		"away":
			if bridge_state == "thinking" and randf() < 0.6:
				gaze_mode = "away"
				gaze_wait = randf_range(1.0, 3.0)
				gaze_off = _random_away()
			else:
				gaze_mode = "camera"
				gaze_wait = randf_range(2.0, 6.0)
		_:
			if randf() < 0.7:
				gaze_mode = "camera"
				gaze_wait = randf_range(2.0, 6.0)
			else:
				gaze_mode = "away"
				gaze_wait = randf_range(1.0, 3.0)
				gaze_off = _random_away()

func _random_away() -> Vector2:
	return Vector2(
		randf_range(18.0, 45.0) * (1.0 if randf() < 0.5 else -1.0),
		randf_range(-10.0, 16.0)
	)

func _cursor_direction(head_pos: Vector3) -> Vector3:
	var cam := get_viewport().get_camera_3d()
	if cam == null:
		return Vector3.ZERO
	var mouse := Vector2(DisplayServer.mouse_get_position() - DisplayServer.window_get_position())
	var o := cam.project_ray_origin(mouse)
	var d := cam.project_ray_normal(mouse)
	var hit: Variant = Plane(Vector3(0, 0, 1), 0.0).intersects_ray(o, d)
	if hit == null:
		return Vector3.ZERO
	var p: Vector3 = hit
	return (p - head_pos).normalized()

func _gaze_delta_q(base: Vector3, want: Vector3, yaw_scale: float, pitch_scale: float, extra_pitch: float) -> Quaternion:
	var up := Vector3.UP
	var bp := base - base.dot(up) * up
	var wp := want - want.dot(up) * up
	var yaw := 0.0
	if bp.length() > 0.001 and wp.length() > 0.001:
		yaw = atan2(up.dot(bp.normalized().cross(wp.normalized())), bp.normalized().dot(wp.normalized()))
	var right := base.cross(up)
	if right.length() < 0.001:
		right = Vector3(1, 0, 0)
	else:
		right = right.normalized()
	var pitch := 0.0
	var bp2 := base - base.dot(right) * right
	var wp2 := want - want.dot(right) * right
	if bp2.length() > 0.001 and wp2.length() > 0.001:
		pitch = atan2(right.dot(bp2.normalized().cross(wp2.normalized())), bp2.normalized().dot(wp2.normalized()))
	return Quaternion(up, yaw * yaw_scale) * Quaternion(right, pitch * pitch_scale + extra_pitch)

func _apply_bone_delta(idx: int, q: Quaternion) -> void:
	var parent := face_sk.get_bone_parent(idx)
	var q_p := Quaternion.IDENTITY
	if parent >= 0:
		q_p = face_sk.get_bone_global_pose(parent).basis.get_rotation_quaternion()
	var g_rest := face_sk.get_bone_global_rest(idx).basis.get_rotation_quaternion()
	face_sk.set_bone_pose_rotation(idx, q_p.inverse() * q * g_rest)

func _animate_breath(delta: float) -> void:
	if face_sk == null or spine_bone < 0:
		return
	_apply_bone_delta(spine_bone, Quaternion(Vector3(1, 0, 0), sin(bob_time * 1.3 - 0.6) * deg_to_rad(0.35) + sin(bob_time * 0.55) * deg_to_rad(0.15)))

func _animate_face(delta: float) -> void:
	if face_mesh == null or blink_shape < 0:
		return
	if blink_time >= 0.0:
		blink_time += delta
	var v := 0.0
	if blink_time < 0.09:
		v = blink_time / 0.09
	elif blink_time < 0.16:
		v = 1.0
	elif blink_time < 0.30:
		v = 1.0 - (blink_time - 0.16) / 0.14
	face_mesh.set_blend_shape_value(blink_shape, clampf(v, 0.0, 1.0))
	if blink_shape2 >= 0:
		face_mesh.set_blend_shape_value(blink_shape2, clampf(v, 0.0, 1.0))
	if blink_time >= 0.30:
		face_mesh.set_blend_shape_value(blink_shape, 0.0)
		if blink_shape2 >= 0:
			face_mesh.set_blend_shape_value(blink_shape2, 0.0)
			if blink_double:
				blink_double = false
				blink_time = 0.0
			else:
				blink_time = -1.0
				blink_wait = randf_range(2.0, 6.0)
	else:
		blink_wait -= delta
		if blink_wait <= 0.0:
			blink_double = randf() < 0.25
			blink_time = 0.0

func _refresh_look() -> void:
	for entry: Array in surface_cache:
		var mi := entry[0] as MeshInstance3D
		var s := entry[1] as int
		var sm := entry[2] as ShaderMaterial
		sm.set_shader_parameter("pale_mix", pale_mix)
		mi.set_surface_override_material(s, sm if android_mode else null)
	if led_ring != null:
		led_ring.visible = android_mode

func _attach_led(root_node: Node3D) -> void:
	var sk: Skeleton3D = null
	var candidates := root_node.find_children("*", "Skeleton3D", true, false)
	if candidates.size() > 0:
		sk = candidates[0] as Skeleton3D
	if sk == null:
		return
	var bone_idx := -1
	var on_chest := true
	for bone_name: String in CHEST_BONES:
		bone_idx = sk.find_bone(bone_name)
		if bone_idx >= 0:
			break
	if bone_idx < 0:
		on_chest = false
		for bone_name: String in HEAD_BONES:
			bone_idx = sk.find_bone(bone_name)
			if bone_idx >= 0:
				break
	if bone_idx < 0:
		return
	var att := BoneAttachment3D.new()
	att.bone_name = sk.get_bone_name(bone_idx)
	sk.add_child(att)
	led_ring = MeshInstance3D.new()
	var torus := TorusMesh.new()
	torus.inner_radius = 0.016
	torus.outer_radius = 0.026
	torus.rings = 32
	led_ring.mesh = torus
	led_mat = StandardMaterial3D.new()
	led_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	led_mat.emission_enabled = true
	led_mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	led_mat.emission_energy_multiplier = 2.5
	led_ring.material_override = led_mat
	led_ring.visible = android_mode
	att.add_child(led_ring)
	if on_chest:
		var bone_global: Transform3D = sk.global_transform * sk.get_bone_global_pose(bone_idx)
		var target: Transform3D = Transform3D(Basis(Vector3(1, 0, 0), -PI / 2), bone_global.origin + Vector3(0.07, 0.06, 0.1))
		led_ring.transform = bone_global.affine_inverse() * target
	else:
		led_ring.rotation_degrees = Vector3(-90, 0, 0)
		led_ring.position = Vector3(0.0946, -0.0101, 0.079)
	_apply_state(bridge_state)

func _poll_bridge(delta: float) -> void:
	ws.poll()
	var rs := ws.get_ready_state()
	if rs == WebSocketPeer.STATE_OPEN:
		reconnect_wait = 0.0
		conn_wait = 0.0
		if not bridge_online:
			bridge_online = true
			print("[bridge] OPEN")
			ws.send_text(JSON.stringify({"type": "get_settings"}))
			_update_hint()
		while ws.get_available_packet_count() > 0:
			var data := ws.get_packet().get_string_from_utf8()
			var msg: Variant = JSON.parse_string(data)
			if msg is Dictionary and msg.get("type") == "state":
				var st := str(msg.get("state", "idle"))
				_apply_state(st)
				var raw: Variant = msg.get("words")
				if st == "talking" and raw is Array and (raw as Array).size() > 0:
					_arm_speech(raw as Array)
			elif msg is Dictionary and msg.get("type") == "command":
				_handle_command(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "settings":
				_apply_settings_msg(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "chat_clipboard_paste_result":
				_chat_paste_result(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "chat_assistant":
				_chat_unlock()
				_chat_append("[b][color=#ff9ed2]Кара:[/color][/b] " + _chat_esc(str(msg.get("text", ""))))
			elif msg is Dictionary and msg.get("type") == "chat_note":
				_chat_append("[color=#8b93a2][i]" + _chat_esc(str(msg.get("text", ""))) + "[/i][/color]")
			elif msg is Dictionary and msg.get("type") == "reminder":
				_chat_open(false)
				_chat_append("[b][color=#ffd350]Напоминание:[/color][/b] " + _chat_esc(str(msg.get("text", ""))))
	elif rs == WebSocketPeer.STATE_CONNECTING:
		conn_wait += delta
		if conn_wait > 8.0:
			print("[bridge] connect timeout, recreating peer")
			conn_wait = 0.0
			reconnect_wait = 2.0
			ws = WebSocketPeer.new()
			ws.connect_to_url(BRIDGE_URL)
	elif rs == WebSocketPeer.STATE_CLOSED:
		if bridge_online:
			bridge_online = false
			print("[bridge] CLOSED")
			_apply_state("idle")
			_update_hint()
		reconnect_wait -= delta
		if reconnect_wait <= 0.0:
			reconnect_wait = 2.0
			print("[bridge] retry connect")
			ws.connect_to_url(BRIDGE_URL)

func _handle_command(msg: Dictionary) -> void:
	match str(msg.get("command", "")):
		"toggle":
			if ui_mode == "manual":
				_set_win_visible(not win_visible)
				_update_hint()
		"drag":
			_set_drag_mode(bool(msg.get("on", false)))
		"show":
			pinned = true
			_set_win_visible(true)
			_update_hint()
		"hide":
			pinned = false
			_set_win_visible(false)
			_update_hint()
		"chat_open":
			_chat_toggle()
		"quit":
			get_tree().quit()

func _letter_key(name: String) -> int:
	var n := name.to_lower()
	if n.length() == 1 and n >= "a" and n <= "z":
		return KEY_A + (n.unicode_at(0) - 97)
	return KEY_NONE

func _apply_settings_msg(msg: Dictionary) -> void:
	var s: Variant = msg.get("settings", {})
	if s is Dictionary:
		var d := s as Dictionary
		if d.has("chat_key"):
			var ck := str(d["chat_key"]).to_lower()
			if ck.length() == 1:
				chat_key = ck
		if d.has("see_hotkey"):
			see_hotkey = str(d["see_hotkey"]).to_lower()
		if d.has("clip_hotkey"):
			clip_hotkey = str(d["clip_hotkey"]).to_lower()
	print("[bridge] settings: chat=%s see=%s clip=%s" % [chat_key, see_hotkey, clip_hotkey])
	_update_hint()

func _apply_state(state: String) -> void:
	bridge_state = state
	if state != "talking":
		speech_active = false
	if STATE_COLORS.has(state):
		state_color = STATE_COLORS[state]
	if ui_mode != "dialog":
		return
	if state == "idle":
		if win_visible and not pinned and autohide_wait < 0.0:
			autohide_wait = autohide_delay
	else:
		autohide_wait = -1.0
		_set_win_visible(true)
		if led_mat != null:
			led_mat.albedo_color = state_color
			led_mat.emission = state_color
	_pick_emotions()
	_update_hint()

func _animate_led() -> void:
	if led_mat == null:
		return
	var speed := 1.2
	var base := 0.85
	var amp := 0.25
	match bridge_state:
		"idle":
			speed = 1.2
			base = 0.85
			amp = 0.25
		"listening":
			speed = 4.0
			base = 1.0
			amp = 0.4
		"thinking":
			speed = 6.0
			base = 1.0
			amp = 0.5
		"talking":
			speed = 8.0
			base = 1.0
			amp = 0.5
		"seeing":
			speed = 5.0
			base = 1.0
			amp = 0.45
		"searching":
			speed = 7.0
			base = 0.9
			amp = 0.45
		"error":
			speed = 0.0
			base = 1.0
			amp = 0.0
	var f := base + amp * (0.5 + 0.5 * sin(bob_time * speed))
	if speed <= 0.0:
		f = base
	var c := Color(
		minf(state_color.r * f, 1.0),
		minf(state_color.g * f, 1.0),
		minf(state_color.b * f, 1.0)
	)
	c.a = win_alpha
	led_mat.albedo_color = c
	led_mat.emission = c

func _update_hint() -> void:
	hint.visible = hint_shown
	if not hint_shown:
		return
	var mode_name := "ручной" if ui_mode == "manual" else "диалоговый"
	var keys_line := HINT % [chat_key.to_upper(), see_hotkey.to_upper(), clip_hotkey.to_upper()]
	hint.text = "%s%s\nЯркость: %.2f · Бледность: %.2f\nРежим: %s · Состояние: %s" % [title_text, keys_line, light_scale, pale_mix, mode_name, bridge_state]

func _build_chat_window() -> void:
	if chat_win != null:
		return
	get_tree().root.gui_embed_subwindows = false
	chat_win = Window.new()
	chat_win.title = "Кара — диалог"
	chat_win.size = Vector2i(432, 560)
	chat_win.min_size = Vector2i(360, 420)
	chat_win.visible = false
	chat_win.files_dropped.connect(_chat_files_dropped)
	chat_win.window_input.connect(_chat_window_input)
	chat_win.close_requested.connect(_chat_hide)
	var panel := PanelContainer.new()
	panel.set_anchors_preset(Control.PRESET_FULL_RECT)
	var panel_sb := StyleBoxFlat.new()
	panel_sb.bg_color = CHAT_PANEL_BG
	panel_sb.set_content_margin_all(10.0)
	panel.add_theme_stylebox_override("panel", panel_sb)
	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 8)
	panel.add_child(vbox)
	chat_log = RichTextLabel.new()
	chat_log.bbcode_enabled = true
	chat_log.scroll_following = true
	chat_log.selection_enabled = true
	chat_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	chat_log.add_theme_font_size_override("normal_font_size", 15)
	chat_log.add_theme_font_size_override("bold_font_size", 15)
	chat_log.add_theme_font_size_override("italics_font_size", 15)
	chat_log.add_theme_color_override("default_color", Color(0.87, 0.89, 0.93))
	vbox.add_child(chat_log)
	chat_attach = Button.new()
	chat_attach.visible = false
	chat_attach.alignment = HORIZONTAL_ALIGNMENT_LEFT
	chat_attach.clip_text = true
	chat_attach.add_theme_font_size_override("font_size", 13)
	chat_attach.pressed.connect(_chat_clear_files)
	vbox.add_child(chat_attach)
	chat_input = TextEdit.new()
	chat_input.placeholder_text = "Напиши Каре… Enter — отправить, Shift+Enter — новая строка"
	chat_input.custom_minimum_size = Vector2(0, 64)
	chat_input.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	chat_input.scroll_fit_content_height = true
	chat_input.add_theme_font_size_override("font_size", 15)
	var input_sb := StyleBoxFlat.new()
	input_sb.bg_color = CHAT_INPUT_BG
	input_sb.set_content_margin_all(8.0)
	input_sb.set_corner_radius_all(6)
	chat_input.add_theme_stylebox_override("normal", input_sb)
	chat_input.add_theme_stylebox_override("focus", input_sb)
	chat_input.gui_input.connect(_chat_input_gui)
	vbox.add_child(chat_input)
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 8)
	chat_voice = CheckButton.new()
	chat_voice.text = "Голос"
	chat_voice.button_pressed = true
	chat_voice.tooltip_text = "Произносить ответы чата вслух"
	chat_voice.add_theme_font_size_override("font_size", 13)
	row.add_child(chat_voice)
	var clear_btn := Button.new()
	clear_btn.text = "Очистить"
	clear_btn.flat = true
	clear_btn.add_theme_font_size_override("font_size", 13)
	clear_btn.pressed.connect(func() -> void: chat_log.clear())
	row.add_child(clear_btn)
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(spacer)
	chat_send_btn = Button.new()
	chat_send_btn.text = "Отправить"
	chat_send_btn.pressed.connect(_chat_send)
	row.add_child(chat_send_btn)
	vbox.add_child(row)
	chat_win.add_child(panel)
	add_child(chat_win)

func _chat_toggle() -> void:
	if chat_win != null and chat_win.visible:
		_chat_hide()
	else:
		_chat_open(true)

func _chat_paste_result(msg: Dictionary) -> void:
	var kind := str(msg.get("kind", "none"))
	if kind == "image":
		var p := str(msg.get("path", ""))
		if p.is_empty():
			return
		if chat_files.size() >= CHAT_MAX_FILES:
			_chat_append("[color=#8b93a2][i]Максимум файлов — %d[/i][/color]" % CHAT_MAX_FILES)
			return
		chat_files.append(p)
		_chat_refresh_attach()
		_chat_append("[color=#8b93a2][i]Вставлено изображение: %s[/i][/color]" % _chat_esc(String(p).get_file()))
	elif kind == "text":
		if chat_input == null:
			return
		var t := str(msg.get("text", ""))
		if not t.is_empty():
			chat_input.insert_text_at_caret(t)

func _chat_open(grab_focus: bool) -> void:
	if chat_win == null:
		_build_chat_window()
	if not chat_win.visible:
		chat_win.show()
		if not chat_placed:
			chat_placed = true
			var bounds := DisplayServer.screen_get_usable_rect(DisplayServer.window_get_current_screen())
			chat_win.position = Vector2i(
				bounds.end.x - chat_win.size.x - 24,
				bounds.position.y + 48
			)
	if grab_focus:
		chat_input.grab_focus()

func _chat_hide() -> void:
	if chat_win != null:
		chat_win.hide()

func _chat_window_input(event: InputEvent) -> void:
	if event is InputEventKey and (event as InputEventKey).pressed and not (event as InputEventKey).echo:
		if (event as InputEventKey).keycode == KEY_ESCAPE:
			_chat_hide()

func _chat_input_gui(event: InputEvent) -> void:
	if event is InputEventKey and (event as InputEventKey).pressed and not (event as InputEventKey).echo:
		var key := (event as InputEventKey).keycode
		if (key == KEY_ENTER or key == KEY_KP_ENTER) and not (event as InputEventKey).shift_pressed:
			chat_input.accept_event()
			_chat_send()
		elif key == KEY_V and (event as InputEventKey).ctrl_pressed:
			chat_input.accept_event()
			if ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
				ws.send_text(JSON.stringify({"type": "chat_clipboard_paste"}))

func _chat_send() -> void:
	if chat_pending:
		return
	if ws.get_ready_state() != WebSocketPeer.STATE_OPEN:
		_chat_append("[color=#ff7a7a][i]Мост с ядром не подключён.[/i][/color]")
		return
	var text := chat_input.text.strip_edges()
	var files := chat_files.duplicate()
	if text.is_empty() and files.is_empty():
		return
	_chat_append("[b][color=#7ab0ff]Ты:[/color][/b] " + _chat_esc(text))
	if files.size() > 0:
		var names: Array[String] = []
		for p in files:
			names.append(String(p).get_file())
		_chat_append("[color=#8b93a2][i]Вложения: %s[/i][/color]" % _chat_esc(", ".join(names)))
	chat_input.text = ""
	chat_files = PackedStringArray()
	_chat_refresh_attach()
	chat_pending = true
	chat_send_btn.disabled = true
	chat_unlock_at = Time.get_ticks_msec() + CHAT_TIMEOUT_MS
	ws.send_text(JSON.stringify({"type": "chat_user", "text": text, "files": Array(files), "voice": chat_voice.button_pressed}))

func _chat_unlock() -> void:
	chat_pending = false
	chat_unlock_at = 0
	if chat_send_btn != null:
		chat_send_btn.disabled = false

func _chat_files_dropped(files: PackedStringArray) -> void:
	for f in files:
		if chat_files.size() >= CHAT_MAX_FILES:
			break
		if not chat_files.has(f):
			chat_files.append(f)
	_chat_refresh_attach()

func _chat_clear_files() -> void:
	chat_files = PackedStringArray()
	_chat_refresh_attach()

func _chat_refresh_attach() -> void:
	if chat_attach == null:
		return
	if chat_files.is_empty():
		chat_attach.visible = false
		return
	var names: Array[String] = []
	for p in chat_files:
		names.append(String(p).get_file())
	chat_attach.text = "Вложения (%d): %s — нажми, чтобы убрать" % [chat_files.size(), ", ".join(names)]
	chat_attach.tooltip_text = "\n".join(names)
	chat_attach.visible = true

func _chat_append(line: String) -> void:
	if chat_log == null:
		return
	chat_log.append_text(line + "\n")

func _chat_esc(s: String) -> String:
	return s.replace("[", "[[")
