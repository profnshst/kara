extends SceneTree

var preview: Node
var stage := 0
var wait := 0.0
var fails: Array[String] = []


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	print("[test] preview instantiated")


func _press_to_avatar(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	preview.get_viewport().push_input(ev)


func _press_global(key: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = key
	ev.physical_keycode = key
	ev.pressed = true
	Input.parse_input_event(ev)


func _check(label: String, ok: bool) -> void:
	print("[test] %s: %s" % [label, "PASS" if ok else "FAIL"])
	if not ok:
		fails.append(label)


func _chat() -> Window:
	return preview.get("chat_win")


func _process(delta: float) -> bool:
	wait -= delta
	match stage:
		0:
			if preview.get("chat_key") == "x":
				print("[test] chat_key=x получен с моста")
				_next(0.5)
			elif wait < -10.0:
				_check("bridge settings chat=x", false)
				return _finish()
		1:
			if wait <= 0.0:
				_press_to_avatar(KEY_X)
				_next(0.4)
		2:
			if wait <= 0.0:
				_check("x (фокус на аватаре) открывает чат", _chat() != null and _chat().visible)
				_press_global(KEY_X)
				_next(0.4)
		3:
			if wait <= 0.0:
				_check("x при открытом чате не закрывает его (клавиша уходит в ввод)", _chat() != null and _chat().visible)
				_press_global(KEY_ESCAPE)
				_next(0.4)
		4:
			if wait <= 0.0:
				_check("esc закрывает чат", _chat() != null and not _chat().visible)
				_press_to_avatar(KEY_C)
				_next(0.4)
		5:
			if wait <= 0.0:
				_check("c (фокус на аватаре) не открывает чат", _chat() != null and not _chat().visible)
				_press_to_avatar(KEY_X)
				_next(0.4)
		6:
			if wait <= 0.0:
				_check("x снова открывает чат", _chat() != null and _chat().visible)
				_press_to_avatar(KEY_X)
				_next(0.4)
		7:
			if wait <= 0.0:
				_check("x снова закрывает чат (toggle)", _chat() != null and not _chat().visible)
				return _finish()
	return false


func _next(delay: float) -> void:
	stage += 1
	wait = delay


func _finish() -> bool:
	if fails.is_empty():
		print("[test] ALL PASS")
	else:
		print("[test] FAILED: ", fails)
	preview.queue_free()
	quit(0 if fails.is_empty() else 1)
	return true
