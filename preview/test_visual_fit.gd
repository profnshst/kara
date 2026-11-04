extends SceneTree

# Регрессия отображения аватара (запускать БЕЗ --headless, нужен рендер).
#
# Две жалобы владельца, которые эта проверка защищает:
#   1. «Отображение Кары обрезано снизу и с боков» — область окна (SetWindowRgn)
#      должна накрывать ВСЮ отрисованную фигуру. Раньше она считалась по
#      габаритам скиннед-меша (bind-поза давала 2272x4623 px против реальных
#      500x740) и падала в «безопасные» 70% окна: по 40 px с боков и 135 px
#      снизу отрезалось.
#   2. «Артефакт причёски» — при скрытии Кары кадр обязан быть пустым, а форма
#      окна — уходить за пределы окна (сквозной ввод). Мусор на экране остаётся
#      не из-за геометрии, а из-за смены формы без перерисовки; это проверяет
#      scripts/check_window_artifacts.ps1.
#
# Метки латиницей: консоль Windows печатает вывод в OEM-кодировке.

var preview: Node
var fails: Array[String] = []
var checks := 0
var started := false


func _initialize() -> void:
	var packed: PackedScene = load("res://preview/preview.tscn")
	preview = packed.instantiate()
	root.add_child(preview)
	preview.set("settings_writes", false)


func _check(label: String, ok: bool) -> void:
	checks += 1
	print("[visfit] %s %s" % ["PASS" if ok else "FAIL", label])
	if not ok:
		fails.append(label)


func _process(_delta: float) -> bool:
	if started:
		return false
	started = true
	_run()
	return false


func _frames(count: int) -> void:
	for i in count:
		await process_frame


func _shot() -> Rect2i:
	await RenderingServer.frame_post_draw
	return root.get_texture().get_image().get_used_rect()


func _run() -> void:
	var waited := 0.0
	while preview.get("avatar") == null and waited < 12.0:
		await _frames(10)
		waited += 0.166
	await _frames(120)   # дать сработать замеру области

	var win := Vector2(DisplayServer.window_get_size())
	var region: Rect2 = preview._silhouette_rect()
	var content: Rect2 = preview.get("content_rect")
	var used := await _shot()
	var visible := Rect2(used)

	_check("замер области выполнен (content=%s)" % str(content),
		content.size.x > 0.0 and content.size.y > 0.0)
	_check("область накрывает отрисованную фигуру (region=%s rendered=%s)" % [str(region), str(visible)],
		region.encloses(visible))
	_check("нет обрезки: слева %.0f сверху %.0f справа %.0f снизу %.0f" % [
			maxf(0.0, region.position.x - visible.position.x),
			maxf(0.0, region.position.y - visible.position.y),
			maxf(0.0, visible.end.x - region.end.x),
			maxf(0.0, visible.end.y - region.end.y)],
		region.encloses(visible))
	_check("область внутри окна", Rect2(Vector2.ZERO, win).encloses(region))
	_check("фигура видна (%.0fx%.0f px)" % [visible.size.x, visible.size.y],
		visible.size.x > win.x * 0.3 and visible.size.y > win.y * 0.3)

	# Все материалы фигуры должны гаснуть: иначе меш останется на экране.
	var fade_set: Dictionary = preview.get("fade_mats")
	var unfaded: Array[String] = []
	for mi: MeshInstance3D in (preview.get("avatar") as Node3D).find_children("*", "MeshInstance3D", true, false):
		for s in mi.mesh.get_surface_count():
			var m := mi.get_active_material(s)
			if m != null and not fade_set.has(m):
				unfaded.append("%s#%d" % [mi.name, s])
	_check("все материалы гаснут (%s)" % (", ".join(unfaded) if unfaded.size() > 0 else "нет исключений"),
		unfaded.is_empty())

	# Скрытие: кадр пуст, форма уходит за окно (сквозной ввод).
	preview._set_win_visible(false)
	preview.set("win_alpha", 0.0)
	preview._apply_window_alpha()
	preview._apply_passthrough(false)
	await _frames(30)
	var hidden := Rect2(await _shot())
	_check("при скрытии кадр пуст (rendered=%s)" % str(hidden), hidden.size.x <= 0.0 or hidden.size.y <= 0.0)
	var poly: PackedVector2Array = preview.get("passthrough_poly")
	var off_window := poly.size() == 3
	_check("при скрытии форма вне окна (%d точек)" % poly.size(), off_window)

	# Возврат: форма снова накрывает фигуру.
	preview._set_win_visible(true)
	preview.set("win_alpha", 1.0)
	preview._apply_window_alpha()
	preview._apply_passthrough(true)
	await _frames(30)
	var region2: Rect2 = preview._silhouette_rect()
	_check("после возврата область накрывает фигуру (region=%s)" % str(region2), region2.encloses(visible))

	print("[visfit] проверок %d, провалов %d" % [checks, fails.size()])
	if fails.size() > 0:
		for f in fails:
			print("[visfit] FAIL: %s" % f)
		quit(1)
		return
	print("[visfit] OK")
	quit(0)
