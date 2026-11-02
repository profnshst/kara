extends SceneTree

# Проба рукопожатия и хартбита: окно поднимается, живёт N секунд и печатает
# итоговое состояние моста. Нужна там, где сценарий не важен — отказ по токену,
# пересоздание peer после 25 с молчания.
#
# Окружение:
#   KARA_E2E_PROBE_WAIT — сколько секунд жить (по умолчанию 10)
#   KARA_E2E_PROBE_TAG  — метка в выводе
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var t := 0.0
var limit := 10.0
var tag := "probe"
var done := false


func _initialize() -> void:
	limit = float(OS.get_environment("KARA_E2E_PROBE_WAIT").strip_edges().to_float())
	if limit <= 0.0:
		limit = 10.0
	tag = OS.get_environment("KARA_E2E_PROBE_TAG").strip_edges()
	if tag.is_empty():
		tag = "probe"
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	# Тесты не должны трогать user://settings.cfg пользователя.
	preview.set("settings_writes", false)
	print("[probe] started tag=%s wait=%.1f" % [tag, limit])


func _process(delta: float) -> bool:
	if done:
		return true
	t += delta
	if t < limit:
		return false
	done = true
	var ws: WebSocketPeer = preview.get("ws")
	print("[probe] TAG=%s t=%.1f ready_state=%d bridge_online=%s last_packet_age=%.1fs win_visible=%s" % [
		tag, t, ws.get_ready_state(), str(preview.get("bridge_online")),
		(Time.get_ticks_msec() - int(preview.get("last_packet_ms"))) / 1000.0,
		str(preview.get("win_visible"))])
	print("[probe] DONE %s" % tag)
	preview.queue_free()
	quit(0)
	return true
