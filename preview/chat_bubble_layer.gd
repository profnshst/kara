extends Control
## Слой-подложка «пузырей» под RichTextLabel окна диалога.
##
## Текст, выделение, ссылки и прокрутку по-прежнему рисует сам RichTextLabel —
## этот слой лишь рисует скруглённые плашки ПОЗАДИ его строк (я — брат-слой в
## том же контейнере, стоит перед ним в дереве). Геометрию берём у
## RichTextLabel: get_paragraph_offset() — y абзаца; get_line_offset() и
## get_line_range() — строки; get_v_scroll_bar().value — прокрутка.
##
## Данные о сообщениях — marks: [{start, end, kind}], где start — первый абзац
## сообщения, end — абзац СЛЕДУЮЩИЙ за ним (как отдаёт get_paragraph_count());
## kind: "user" | "assistant" | "note". Цвета — из CHAT_THEMES (bubble_*).
##
## Пузырь: скруглённая плашка (радиус 16, нижний «хвостовой» угол 5), слева —
## ассистент и заметки, справа — пользователь (его текст выровнен вправо
## BBCode-тегом [right] в _chat_send). Ширина — по самой длинной строке
## сообщения (оценка по шрифту текста с запасом), не шире max_ratio ширины.

var log: RichTextLabel = null
var marks: Array = []
var colors: Dictionary = {}       # kind -> Color (фон пузыря)
var radius := 16.0
var tail_radius := 5.0
var pad_x := 11.0
var min_width := 30.0
var max_ratio := 0.84
#: Запас к измеренной ширине строки: в строках бывает жирный/курсив, которые
#: шире обычного шрифта, — пузырь не должен оказаться уже текста.
var width_slack := 1.10
var extra_slack := 10.0


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	clip_contents = false


func refresh() -> void:
	queue_redraw()


func _draw() -> void:
	if log == null or not is_instance_valid(log):
		return
	if marks.is_empty() or colors.is_empty():
		return
	var view_w := size.x
	var view_h := size.y
	if view_w <= 1.0 or view_h <= 1.0:
		return
	var parsed := log.get_parsed_text()
	var line_count := log.get_line_count()
	var sb: VScrollBar = log.get_v_scroll_bar()
	var scroll := sb.value if sb != null else 0.0
	var font: Font = log.get_theme_font("normal_font")
	var fs: int = log.get_theme_font_size("normal_font_size")
	if font == null:
		return
	# Строки: [y в координатах контента, from, to] — по ним считаем ширину.
	var lines: Array = []
	for i in line_count:
		var rng := log.get_line_range(i)
		lines.append([float(log.get_line_offset(i)), int(rng.x), int(rng.y)])
	# Поля содержимого RichTextLabel (StyleBox «normal»): текст начинается не с 0.
	var margin_l := 12.0
	var margin_r := 12.0
	var sbox := log.get_theme_stylebox("normal")
	if sbox != null:
		margin_l = sbox.get_margin(SIDE_LEFT)
		margin_r = sbox.get_margin(SIDE_RIGHT)
	var inner_l := margin_l
	var inner_r := view_w - margin_r

	for m in marks:
		if not (m is Dictionary):
			continue
		var kind := str((m as Dictionary).get("kind", "note"))
		var col: Color = colors.get(kind, Color(0, 0, 0, 0))
		if col.a <= 0.0:
			continue
		var start := int((m as Dictionary).get("start", 0))
		var end := int((m as Dictionary).get("end", 0))
		var y0c := float(log.get_paragraph_offset(start))
		var y1c := float(log.get_paragraph_offset(end))
		var y0 := y0c - scroll
		var y1 := y1c - scroll
		if y1 <= 1.0 or y0 >= view_h - 1.0:
			continue
		# Ширина — по самой длинной строке сообщения.
		var w := 0.0
		for ln in lines:
			var ly: float = ln[0]
			if ly + 0.01 < y0c or ly >= y1c - 0.01:
				continue
			var t := parsed.substr(int(ln[1]), int(ln[2]) - int(ln[1])).strip_edges()
			if t.is_empty():
				continue
			var tw := font.get_string_size(t, HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x
			w = maxf(w, tw)
		if w <= 0.0:
			continue
		w = clampf(w * width_slack + extra_slack + pad_x * 2.0, min_width, maxf(min_width, view_w * max_ratio))
		var bx := inner_l - pad_x
		if kind == "user":
			bx = inner_r + pad_x - w
		var rect := Rect2(bx, y0 + 1.0, w, maxf(14.0, y1 - y0 - 2.0))
		var sbx := StyleBoxFlat.new()
		sbx.bg_color = col
		sbx.set_corner_radius_all(int(radius))
		if kind == "user":
			sbx.corner_radius_bottom_right = int(tail_radius)
		else:
			sbx.corner_radius_bottom_left = int(tail_radius)
		sbx.anti_aliasing = true
		draw_style_box(sbx, rect)
