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


func _check(label: String, ok: bool) -> void:
	print("[test] %s: %s" % [label, "PASS" if ok else "FAIL"])
	if not ok:
		fails.append(label)


func _chat_files() -> int:
	var f: Variant = preview.get("chat_files")
	return (f as PackedStringArray).size()


func _process(delta: float) -> bool:
	wait -= delta
	match stage:
		0:
			if preview.get("chat_key") == "c" and preview.get("bridge_online"):
				preview._chat_open(false)
				preview.ws.send_text(JSON.stringify({"type": "chat_clipboard_paste"}))
				print("[test] paste request sent")
				_next(0.3)
			elif wait < -10.0:
				_check("bridge online", false)
				return _finish()
		1:
			if _chat_files() >= 1:
				var files: Variant = preview.get("chat_files")
				var p := String((files as PackedStringArray)[0])
				_check("картинка приложена: %s" % p.get_file(), FileAccess.file_exists(p))
				var attach: Variant = preview.get("chat_attach")
				_check("кнопка вложений видна", attach != null and (attach as Button).visible)
				_preview_text()
				_next(0.3)
			elif wait < -8.0:
				_check("картинка приложена", false)
				return _finish()
		2:
			if wait <= 0.0:
				var input: Variant = preview.get("chat_input")
				_check("текст вставлен в поле", input != null and str((input as TextEdit).text) == "тест")
				return _finish()
	return false


func _preview_text() -> void:
	preview._chat_paste_result({"type": "chat_clipboard_paste_result", "kind": "text", "text": "тест"})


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
