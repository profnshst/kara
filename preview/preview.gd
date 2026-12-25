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
const HINT := "\nG — андроид-стиль · -/= — бледность · [/] — яркость · M — режим · H — скрыть · %s — диалог (когда окно активно) · Ctrl+Alt+тащи — переместить · Ctrl+Alt+колесо — зум · B — подложка · Esc ×2 — выход · %s — экран · %s — буфер"
const ANDROID_SHADER := preload("res://preview/android_skin.gdshader")
const ANDROID_ALPHA_SHADER := preload("res://preview/android_skin_alpha.gdshader")
#: Буква на бейдже — как в ярлыке программы: «К» внутри кольца индикации
#: (просьба владельца 29.11.2026). Цвет буквы берётся у кольца — того же цвета
#: состояния (просьба владельца: «букву сделай того же цвета, что и кольцо»).
const BADGE_LETTER := "К"
const BADGE_LETTER_OUTLINE := Color(0.05, 0.08, 0.14, 1.0)
#: Личный вид LED-индикатора «только для нашей Кары» (25.12.2026): снежинка из
#: preview/assets/led_snowflake.svg вместо кольца. 512 px текстуры → ~8 см
#: (pixel_size); буква «К» в центре меньше — под тёмный диск снежинки.
const LED_SNOW_SRC := "res://preview/assets/led_snowflake.svg"
const LED_SNOW_PIXEL_SIZE := 0.000125
const LED_LABEL_PIXEL_SIZE := 0.00016
const LED_LABEL_PIXEL_SIZE_SNOW := 0.00008
const BRIDGE_HOST_DEFAULT := "127.0.0.1"
const BRIDGE_PORT_DEFAULT := "9876"
# Дефолты настроек — только чтение: в экспортированной сборке res:// недоступен для записи.
const SETTINGS_PATH := "res://preview/settings.cfg"
# Пользовательский слой настроек: сюда реально пишет save().
const USER_SETTINGS_PATH := "user://settings.cfg"
const HEARTBEAT_S := 10.0
#: Через сколько прятать панель подтверждения, если ответа нет. Чуть больше
#: таймаута ядра (CONFIRM_TIMEOUT = 60 с), чтобы панель не пропала раньше.
const CONFIRM_UI_TIMEOUT := 65.0
const BRIDGE_TIMEOUT_S := 25.0
const SLEEP_POLL_S := 0.25
const QUIT_CONFIRM_MS := 3000
#: Как часто страховочно проверять, что окно всё ещё в верхней полосе Z-порядка.
const TOPMOST_CHECK_S := 2.0
#: С какого расхождения часы речи выравниваются по метке ядра «at» (порции
#: досылки слов): ниже порога — это дрожь моста, а не уход липсинка.
const LIPSYNC_RESYNC_S := 0.12
#: Мягкое отпускание рта в паузе между словами/фразами, 1/с. За ~0,4 с рот
#: приходит почти в покой: в коротких паузах артикуляция не сбрасывается рывком
#: (жалоба владельца на дёрганье), в длинной паузе рот закрывается спокойно.
const MOUTH_GAP_DECAY := 11.0
#: Сколько держим последнюю визему в паузе между словами. Короткая пауза
#: (запятая) — живая артикуляция, длинная (точка, конец фразы) — рот закрыт:
#: иначе он «работает в паузах» (жалоба владельца 03.12.2026).
const MOUTH_HOLD_S := 0.08
#: Сколько ждут кнопки подтверждения, прежде чем принимать нажатия: гасит
#: «прилетевший» клик, когда окно подняли поверх и курсор оказался над кнопкой.
const CONFIRM_ARM_S := 0.3
#: Размер всплывающего окна вопроса. Достаточно широко, чтобы длинное
#: описание пути переносилось, а не обрезалось.
#: Отступ внутри окна вопроса и высота кнопок — из них считается нужная
#: высота окна по тексту (reset_size() для этого не годится).
const CONFIRM_MARGIN := 14
const CONFIRM_BUTTON_H := 34
#: Быстрый двойной Esc — аварийный стоп (глушит выполнение инструментов, не выход).
const STOP_CONFIRM_MS := 600
const BACKOFF_STEPS: Array[float] = [1.0, 2.0, 4.0, 8.0, 30.0]
#: Отступ области окна вокруг отрисованной фигуры (пиксели).
const CONTENT_MARGIN := 12.0
#: Через сколько после изменения сцены замерять область (кадры должны устояться).
const CONTENT_MEASURE_DELAY := 0.4
#: Не чаще раза в секунду: замер читает кадр с GPU (полный readback), а силуэт
#: так часто не меняется — иначе заметен микрофриз ровно в момент показа окна.
const CONTENT_MEASURE_MIN_GAP := 1.0
#: Сколько пакетов разбираем за один кадр: всплеск (пачка строк чата, напоминания)
#: не должен растягивать кадр — остаток очереди разберём следующим кадром.
const BRIDGE_PACKETS_PER_FRAME := 64
#: Ниже этой доли площади замер считается мусором и не применяется.
const CONTENT_MIN_AREA := 0.08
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
#: Размер окна аватара (масштаб): 600×900 × 0.8–1.5 (настройка «Аватар»).
var window_scale := 1.0
#: Ставили ли окно по сохранённой позиции (иначе центрируем в _ready).
var _placed_from_settings := false
#: Заглушки для шейдеров: белая (albedo), нейтральная нормаль (0.5,0.5,1) и
#: чёрная (spec=0). Раньше вместо нормали стоял white_tex — (1,1,1) как
#: нормаль заваливает её и даёт белые блики там, где своих карт нет (волосы,
#: ресницы) — замечание владельца 18.12.2026: «белые блики в волосах».
var neutral_normal_tex: ImageTexture
var black_tex: ImageTexture
var surface_cache: Array = []
var led_ring: MeshInstance3D
var led_mat: StandardMaterial3D
#: Буква «К» внутри кольца: бейдж вместо голого кольца (как в ярлыке программы).
var led_label: Label3D
#: Белая подложка внутри кольца бейджа (владелец 18.12.2026: «внутри кольца
#: розовую рубашку закрасить белым цветом»).
var led_disc: MeshInstance3D
#: Снежинка вместо кольца — личный вид LED-индикатора «только для нашей Кары»
#: (25.12.2026). По умолчанию выключен: у всех остальных кольцо и «К».
#: Включается в settings.json ключом «avatar_led»: "snowflake" (дефолт "ring").
var led_snowflake := false
#: Спрайт снежинки (billboard) и торус кольца — чтобы вернуть прежний вид.
var led_snow: Sprite3D
var led_torus: TorusMesh
var face_mesh: MeshInstance3D
#: Блики в глазах (catchlight): два маленьких билборд-квадрика у костей глаз.
var catchlights: Array[MeshInstance3D] = []
var blink_shape := -1
var blink_shape2 := -1
var blink_time := -1.0
var blink_double := false
var blink_wait := 3.0
var state_color := Color(0.1, 0.35, 1.0)
var white_tex: ImageTexture
var title_text := ""
var ws := WebSocketPeer.new()
var bridge_host := BRIDGE_HOST_DEFAULT
var bridge_port := BRIDGE_PORT_DEFAULT
var reconnect_wait := 0.0
var conn_wait := 0.0
var backoff_i := 0
var ping_wait := HEARTBEAT_S
var last_packet_ms := 0
var sleep_poll_wait := 0.0
var quit_armed_ms := 0
var model_error := ""
var passthrough_dirty := true
var passthrough_block := false
# Последняя область, отправленная в window_set_mouse_passthrough (SetWindowRgn):
# 0 точек — всё окно, 4 — силуэт.
var passthrough_poly := PackedVector2Array()
#: Реально отрисованная область аватара в пикселях окна (по альфе кадра).
#: Именно она задаёт форму окна: у скиннед-меша габариты «в покое» в разы больше
#: самой фигуры, и расчёт по ним обрезал Кару с боков и снизу.
var content_rect := Rect2()
#: Таймер до замера области; -1 — замер не запланирован.
var content_measure_wait := -1.0
var content_measuring := false
#: Когда последний раз реально читали кадр для замера (мс): троттлинг ≥1 с.
var content_measure_last_ms := 0
var ui_mode := "dialog"
var win_visible := false
var win_alpha := 0.0
#: Реальное состояние окна, как его видит ядро: shown | hidden | minimized.
#: Пусто — ещё не сообщали (окно отчитывается при смене и при открытии моста).
var visibility_state := ""
# Тестовый шов: оконная сцена подменяет отправку, чтобы видеть сообщения.
# В обычной работе пусто → сообщение уходит в сокет.
var visibility_send_callable := Callable()
#: Сколько раз окно возвращали в верхнюю полосу Z-порядка (для проверок и лога).
var topmost_reasserts := 0
#: Пауза «поверх всех»: ядро держит её, пока открыто меню трея (иначе меню
#: уходит под всегда-сверху аватар). Пока пауза активна, _ensure_on_top молчит.
var topmost_paused := false
#: Пауза до следующей страховочной проверки «поверх всех», с.
var topmost_wait := TOPMOST_CHECK_S
var fade_seconds := 1.0
var autohide_delay := 4.0
var autohide_wait := -1.0
var drag_active := false
var drag_off := Vector2i.ZERO
var drag_mode := false
var pinned := false
var hint_shown := false
# Было ли взаимодействие с момента запуска. Нужно, чтобы Кара не исчезала от
# первого же idle: ядро присылает его сразу при подключении, и окно уходило в
# прозрачность через 4 секунды после запуска — со стороны это выглядело как
# «у Кары нет визуализации».
var wake_seen := false
var saved_model := 0
var fade_mats: Dictionary = {}
var settings_writes := true
var bridge_state := "idle"
var bridge_online := false
#: Типы сообщений, о которых уже предупредили (чтобы не спамить каждый кадр).
var bridge_unknown_seen := {}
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
#: Последняя артикуляция и время паузы: в паузах рот мягко отпускает её, а не
#: сбрасывается в покой рывком (жалоба владельца на дёрганье между фразами).
var mouth_last_slot := 0
var mouth_last_amp := 0.0
var mouth_gap_s := 0.0
var emot_cur := {}
var emot_tgt := {}
var speech_words: Array = []
var speech_t0 := 0
var speech_total := 0.0
var speech_active := false
var word_cur := 0
#: Сколько раз часы речи выравнивали по метке ядра «at» (проверки и диагностика).
var lipsync_resyncs := 0
#: Последний сдвиг часов речи, с (плюс — губы были впереди звука).
var lipsync_shift_s := 0.0
var model_index := 2
var cam_min := 1.0
#: Ближняя граница приближения: в портрете отличается от cam_min (там он
#: зафиксирован как база — отдаление запрещено), приближать можно до 0,22.
var cam_min_zoom := 0.22
var cam_max := 5.5
var cam_step := 0.25
var chat_win: Window
var chat_log: RichTextLabel
var chat_input: TextEdit
var chat_attach: Label
var chat_attach_clear: Button
var chat_voice: CheckButton
var chat_send_btn: Button
#: Кнопки размера шрифта чата («A−»/«A+») и сам размер в пунктах.
var chat_font_minus: Button
var chat_font_plus: Button
var chat_font_size := CHAT_FONT_DEFAULT
#: Загруженные шрифты окна диалога (FontVariation поверх вариативных TTF).
var chat_font_display: Font = null
var chat_font_text: Font = null
var chat_fonts_ready := false
#: Строка статуса «Кара думает… N с» с пульсирующей точкой.
var chat_status_row: HBoxContainer
var chat_status_dot: ChatPulseDot
var chat_status_label: Label
var chat_status_since := 0
#: Тема окна диалога: ключ CHAT_THEMES («dark»/«light»), хранится в settings.cfg.
var chat_theme := "dark"
#: Размер окна диалога. По умолчанию 432×560; выбранный владельцем размер
#: (view/chat_size) запоминается и в следующий раз окно поднимается таким же
#: (просьба 20.12.2026: «размер окна должен подниматься такой, какой я сделал»).
var chat_size := Vector2i(432, 560)
#: Защита от записи размера, который выставили мы сами (сборка/подгонка под экран).
var chat_size_guard := false
#: Когда (мс) записать отложенный размер: при перетаскивании рамки size_changed
#: приходит десятки раз, settings.cfg пишем один раз — через 0.4 с после последнего.
var chat_size_save_at := 0
#: Стильбоксы панели и поля ввода: их перекрашивает _apply_chat_theme.
var chat_panel_sb: StyleBoxFlat
var chat_input_sb: StyleBoxFlat
#: Лёгкая тема как ресурс Theme: подписывается на chat_win в светлом режиме
#: (в тёмной chat_win.theme = null — вид как до появления тем).
var chat_light_theme: Theme
#: Кнопка «Тема» рядом с A−/A+ и её обработчик.
var chat_theme_btn: Button
#: Кнопка «Добавить файл» и диалог выбора (нативный, системный).
var chat_file_btn: Button
#: Кнопка «Очистить» — акцентная, как «Отправить» (см. _chat_style_accent_buttons).
var chat_clear_btn: Button
var chat_file_dialog: FileDialog
#: Панель подтверждения («Разрешить»/«Отмена») и её состояние.
#: Всплывающее окно вопроса (отдельное от чата и аватара).
#: Сколько кадров ещё подправлять позицию окна вопроса (менеджеры окон
#: применяют своё размещение уже после показа).
#: Когда снова можно поднимать главное окно при открытом вопросе.
#: Раньше подъём шёл КАЖДЫЙ КАДР: окно владельца выталкивалось наверх ~60 раз в
#: секунду, и работать в других окнах было нельзя (аудит 05.12.2026).
var confirm_wake_at := 0.0
#: Слой внутри главного окна для такого показа.
var confirm_layer: CanvasLayer
var confirm_log_path := ""

var confirm_panel: Panel
var confirm_label: Label
#: Кнопки панели: нужны полями, чтобы вопрос ставил фокус на «Отмену»
#: (случайный Enter тогда ничего не разрешает).
var confirm_ok_btn: Button
var confirm_no_btn: Button
var confirm_id := ""
var confirm_deadline := 0.0
#: Пока висит вопрос, окно не отдаём автоскрытию (иначе вопрос исчезнет вместе
#: с окном через 4 с) и помним прежнюю «пришпиленность», чтобы вернуть её после.
var confirm_hold := false
var confirm_saved_pinned := false
#: «Взведение» кнопок: первые CONFIRM_ARM_S секунд нажатия не принимаем — гасит
#: случайный клик, прилетевший в только что поднятое окно.
var confirm_arm_left := 0.0
# Тестовый шов: e2e-сцена подменяет отправку ответа, чтобы не поднимать мост.
# В обычной работе пусто → ответ уходит в сокет.
var confirm_send_callable := Callable()
#: Тестовый шов: если задан, отправка сообщения в чате идёт через него (в проверках
#: так видно, что именно уходит в ядро, — вложения в том числе).
var chat_send_callable := Callable()
var chat_files := PackedStringArray()
var chat_pending := false
var chat_placed := false
var chat_unlock_at := 0
# Тестовый шов: e2e-сцена подменяет системное открытие ссылки, чтобы прогон
# не запускал настоящий браузер. В обычной работе пусто → OS.shell_open.
var shell_open_callable := Callable()
# Регулярка допустимого адреса: только http/https, регистр не важен.
var chat_url_re: RegEx
# Регулярки разметки вызова инструмента (компилируются при первом ответе).
var chat_tool_tag_re: RegEx
var chat_tool_name_re: RegEx
var chat_space_re: RegEx
var chat_letter_re: RegEx
# Сырой BBCode, попавший в лог чата (хвост длиной до CHAT_RAW_MAX).
var chat_log_raw := ""
#: Контекстное меню лога чата («Копировать», «Выделить всё», «Очистить окно»).
var chat_menu: PopupMenu
#: Регулярки конвертера обычного текста в BBCode (абзацы/списки/заголовки).
var chat_bold_re: RegEx
var chat_italic_re: RegEx
var chat_list_re: RegEx
var chat_heading_re: RegEx
#: Тестовый шов: подмена отправки подтверждения показа (chat_shown).
var chat_shown_send_callable := Callable()
#: Сколько подтверждений показа отправлено (проверки и диагностика).
var chat_shown_reports := 0
#: Последний отправленный/подготовленный прямоугольник показа (проверки).
var chat_shown_rect := Rect2i()

#: Темы окна диалога: «dark» (как было с первой версии) и «light». Роли:
#: panel_bg/input_bg — фоны; text — основной текст; control — подписи и кнопки;
#: accent — «Ты:»; assistant — «Кара:»; agent — другой клиент моста; muted —
#: служебные заметки; title — заголовок блока и напоминание; stop — «Стоп!»;
#: error — ошибки. Цвета для BBCode — строки-хексы, фоны — Color. Палитра
#: светлой темы темнее: акценты обязаны читаться на светлом фоне. Старые строки
#: лога не перекрашиваются — их цвета уже зашиты в BBCode-хвост (chat_log_raw).
const CHAT_THEMES := {
	"dark": {
		"panel_bg": Color(0.13, 0.14, 0.18),
		"input_bg": Color(0.19, 0.2, 0.25),
		"text": Color(0.87, 0.89, 0.93),
		"control": Color(0.87, 0.89, 0.93),
		"accent": "7ab0ff",
		"assistant": "ff9ed2",
		"agent": "c9a0ff",
		"muted": "8b93a2",
		"title": "ffd350",
		"stop": "ff9e4a",
		"error": "ff7a7a",
	},
	"light": {
		"panel_bg": Color(0.94, 0.95, 0.97),
		"input_bg": Color(1.0, 1.0, 1.0),
		"text": Color(0.15, 0.17, 0.22),
		"control": Color(0.15, 0.17, 0.22),
		"accent": "2b5fb8",
		"assistant": "b03a86",
		"agent": "6a3fb0",
		"muted": "5f6b7a",
		"title": "8a6a00",
		"stop": "b05a1a",
		"error": "b83232",
	},
}
const CHAT_MAX_FILES := 8
#: Фильтры диалога выбора файла. Порядок — как в core/chatcontent.py: сначала то,
#: что Кара читает как документ, потом картинки, потом всё остальное.
#: (PackedStringArray в const нельзя — не константное выражение, собираем на месте.)
const CHAT_FILE_FILTERS := [
	"*.txt, *.md, *.pdf, *.docx, *.xlsx, *.csv, *.json, *.log, *.py, *.js, *.ts, *.html, *.xml, *.yml ; Что Кара читает",
	"*.png, *.jpg, *.jpeg, *.webp, *.bmp, *.gif ; Картинки",
	"*.* ; Все файлы",
]
const CHAT_TIMEOUT_MS := 180_000
# Лог чата живёт всю сессию: без предела RichTextLabel копит абзацы и память.
const CHAT_MAX_LINES := 400
# Сырой BBCode лога для проверок разметки: держим только хвост.
const CHAT_RAW_MAX := 32768
const CHAT_RAW_KEEP := 16384
# Размер шрифта чата: один на окно (лог, поле ввода, подписи вложений).
# Диапазон 11…20 pt, шаг 1. Дефолт 15 — ровно тот вид, который был у окна до
# появления кнопок: лог и поле ввода стояли на 15 pt, подписи — на 13/12.
const CHAT_FONT_MIN := 11
const CHAT_FONT_MAX := 20
const CHAT_FONT_STEP := 1
const CHAT_FONT_DEFAULT := 15
# Шрифты окна диалога (OFL, preview/fonts): Unbounded — имена, заголовки и
# кнопки (жирный), Manrope — основной текст. Файлов нет — штатный шрифт Godot.
const CHAT_FONT_DISPLAY_PATH := "res://preview/fonts/unbounded-var.ttf"
const CHAT_FONT_TEXT_PATH := "res://preview/fonts/manrope-var.ttf"
# Разметка вызова инструмента, пришедшая от модели ОБЫЧНЫМ текстом. Набор
# разделителей — как в ядре (core/speech.py::_TOOL_TAG_RE): кроме ASCII «|» и «_»
# модель выдаёт полноширинные «｜» (U+FF5C) и «▁» (U+2581), а в форме
# «<｜tool▁calls｜>» нет ни одного ASCII-слова — прежние проверки её не видели и
# служебный вызов уходил в окно как текст ответа.
const TOOL_TAG_PATTERN := '<[|｜▁\\s]*/?[|｜▁\\s]*(?:tool[▁_]?calls?|function[▁_]?calls?|tool[▁_]?use|tool[▁_]?result|tool[▁_]?name|tool[▁_]?input|invoke\\w*|parameter\\w*|dsml\\w*)[^>]{0,300}>?|antml\\s*:[a-z_]{0,40}(?:\\s+[a-z_]{1,30}\\s*=\\s*["\'][^"\']{0,80}["\'])*'
#: Имя инструмента, оставшееся от вырезанной разметки («read_file») — не ответ.
const TOOL_NAME_ONLY_PATTERN := '^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$'
#: Что показать, если от ответа осталась одна разметка.
const TOOL_MARKUP_FALLBACK := "Готово."

func _ready() -> void:
	# Окно вопроса о разрешении строим СРАЗУ, а не вместе с окном чата:
	# чат мог быть ни разу не открыт, и запрос разрешения пропадал —
	# владелец не видел его вовсе (жалоба 03.12.2026).
	_build_confirm_panel(null)
	# Ограничиваем FPS: анимации плавные, лишняя нагрузка не нужна.
	Engine.max_fps = 60
	# Порт/хост ядра настраиваются через окружение (по умолчанию 9876/127.0.0.1).
	bridge_host = OS.get_environment("KARA_BRIDGE_HOST").strip_edges()
	if bridge_host.is_empty():
		bridge_host = BRIDGE_HOST_DEFAULT
	bridge_port = OS.get_environment("KARA_BRIDGE_PORT").strip_edges()
	if bridge_port.is_empty():
		bridge_port = BRIDGE_PORT_DEFAULT
	var img := Image.create(1, 1, false, Image.FORMAT_RGBA8)
	img.fill(Color.WHITE)
	white_tex = ImageTexture.create_from_image(img)
	var nimg := Image.create(1, 1, false, Image.FORMAT_RGBA8)
	nimg.fill(Color(0.5, 0.5, 1.0, 1.0))
	neutral_normal_tex = ImageTexture.create_from_image(nimg)
	var bimg := Image.create(1, 1, false, Image.FORMAT_RGBA8)
	bimg.fill(Color(0, 0, 0, 1))
	black_tex = ImageTexture.create_from_image(bimg)
	_load_settings()
	if not _placed_from_settings:
		get_window().move_to_center()
	_apply_light_scale()
	_setup_glow()
	DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_ALWAYS_ON_TOP, true)
	# Показываем Кару при запуске. В диалоговом режиме раньше окно стартовало
	# полностью прозрачным и оставалось таким до первого события ядра — со стороны
	# это выглядело как «у Кары нет визуализации». Дальше автозатухание по idle
	# работает как прежде.
	win_visible = true
	win_alpha = 1.0
	_apply_passthrough(win_visible)
	_connect_bridge()
	_load_model(saved_model)

func _exit_tree() -> void:
	_save_settings()
	# Закрываем мост, чтобы ядро не ждало оборванный сокет.
	ws.close()

func _unhandled_input(event: InputEvent) -> void:
	if _confirm_escape_pressed(event):
		return
	if event is InputEventKey and event.pressed and not event.echo:
		var ev := event as InputEventKey
		# Невидимое окно не должно ловить клавиши: иначе «спящая» Кара
		# перехватывает горячие клавиши поверх всех окон. Но клавиши возврата
		# (M — режим, H — показать, F1 — подсказка) обязаны работать, иначе
		# Кару нельзя вернуть из самого окна.
		if win_alpha <= 0.001 and (chat_win == null or not chat_win.visible):
			var wake_code := (event as InputEventKey).keycode
			if wake_code != KEY_M and wake_code != KEY_H and wake_code != KEY_F1:
				return
		if ev.keycode != KEY_ESCAPE:
			quit_armed_ms = 0
		var chat_code := _letter_key(chat_key)
		if chat_code != KEY_NONE and (ev.keycode == chat_code or ev.physical_keycode == chat_code):
			_chat_toggle()
		else:
			# Оформление аватара: G, -/=, [/] — общий обработчик с окном чата.
			if _handle_view_hotkey(ev):
				return
			match ev.keycode:
				KEY_B:
					backdrop.visible = not backdrop.visible
					passthrough_dirty = true
				KEY_M:
					set_ui_mode("manual" if ui_mode == "dialog" else "dialog")
				KEY_H:
					if ui_mode == "manual":
						_set_win_visible(not win_visible)
						_update_hint()
				KEY_F1:
					hint_shown = not hint_shown
					passthrough_dirty = true
					_update_hint()
				KEY_ESCAPE:
					if chat_win != null and chat_win.visible:
						_chat_hide()
					elif quit_armed_ms > 0 and Time.get_ticks_msec() - quit_armed_ms <= STOP_CONFIRM_MS:
						# Быстрый двойной Esc — АВАРИЙНЫЙ СТОП: глушим выполнение
						# инструментов и не выходим (выход — вторым Esc помедленнее
						# или через трей).
						quit_armed_ms = 0
						_request_emergency_stop()
					elif quit_armed_ms > 0 and Time.get_ticks_msec() - quit_armed_ms <= QUIT_CONFIRM_MS:
						get_tree().quit()
					else:
						# Молчаливый выход запрещён: просим подтвердить повторным Esc
						# (полноценный выход — через трей ядра).
						quit_armed_ms = Time.get_ticks_msec()
						hint_shown = true
						passthrough_dirty = true
						_update_hint()
						push_warning("[ui] Esc: ещё раз быстро — стоп, ещё раз в течение 3 с — выход")
	elif event is InputEventMouseButton and drag_mode:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			if mb.pressed:
				drag_active = true
				drag_off = Vector2i(get_viewport().get_mouse_position())
			elif drag_active:
				drag_active = false
				_save_settings()
		elif mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_UP:
			# Приближение: в портрете — до cam_min_zoom (чуть ближе базовой), в
			# остальных режимах — до cam_min как раньше.
			camera.position.z = maxf(camera.position.z - cam_step, cam_min_zoom)
			passthrough_dirty = true
			_schedule_content_measure(true)
		elif mb.pressed and mb.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			# Отдаление: в портрете запрещено владельцем (cam_max = база) — колесо
			# вниз ничего не делает; в остальных режимах — до cam_max.
			camera.position.z = minf(camera.position.z + cam_step, cam_max)
			passthrough_dirty = true
			_schedule_content_measure(true)
	elif event is InputEventMouseMotion and drag_active:
		DisplayServer.window_set_position(DisplayServer.window_get_position() + Vector2i(get_viewport().get_mouse_position()) - drag_off)
		passthrough_dirty = true

func _process(delta: float) -> void:
	# Окно могли свернуть снаружи (Win+D, кнопка в панели задач): пока Кара
	# должна быть на экране — сообщаем ядру состояние minimized; пока скрыта —
	# просто снимаем сворачивание, чтобы окно не осталось свёрнутым и невидимым.
	if _os_window_minimized():
		if _want_shown():
			_report_visibility()
		else:
			_undo_stray_minimize()
	# Страховка «поверх всех»: Windows умеет вынести окно из верхней полосы
	# Z-порядка, оставив бит WS_EX_TOPMOST в exstyle (Win+D, смена формы окна,
	# чужие окна поверх). Раз в TOPMOST_CHECK_S подтверждаем флаг, пока Кара
	# должна быть видна.
	topmost_wait -= delta
	if topmost_wait <= 0.0:
		topmost_wait = TOPMOST_CHECK_S
		if _want_shown():
			_ensure_on_top()
	_chat_status_tick()
	_chat_size_save_tick()
	if win_alpha <= 0.001:
		# «Спящий» режим: окно скрыто. Анимации и лицо не считаем, но мост
		# всё равно опрашиваем редко — иначе напоминания от ядра не дойдут.
		sleep_poll_wait -= delta
		if sleep_poll_wait <= 0.0:
			sleep_poll_wait = SLEEP_POLL_S
			_poll_bridge(SLEEP_POLL_S)
		_update_window_fade(delta)
		_check_chat_timeout()
		return
	sleep_poll_wait = 0.0
	bob_time += delta
	avatar_root.position.y = sin(bob_time * 1.3) * 0.005 + sin(bob_time * 0.9 + 1.7) * 0.002
	_poll_bridge(delta)
	_update_window_fade(delta)
	if content_measure_wait >= 0.0:
		content_measure_wait -= delta
		if content_measure_wait < 0.0:
			content_measure_wait = -1.0
			_measure_content_rect()
	if passthrough_dirty:
		_update_passthrough()
	_animate_led()
	_animate_face(delta)
	_animate_mouth(delta)
	_animate_emotion(delta)
	_animate_gaze(delta)
	_animate_breath(delta)
	_update_catchlights()
	_check_chat_timeout()
	_confirm_tick()

func _check_chat_timeout() -> void:
	if chat_pending and chat_unlock_at > 0 and Time.get_ticks_msec() > chat_unlock_at:
		_chat_unlock()
		_chat_append("[color=#%s][i]Ядро не ответило — проверь, что Kara core запущен.[/i][/color]" % _chat_hex("muted"))

func _load_model(index: int) -> void:
	if is_instance_valid(avatar):
		avatar.queue_free()
	avatar = null
	led_ring = null
	led_mat = null
	led_label = null
	led_disc = null
	led_snow = null
	led_torus = null
	for q: MeshInstance3D in catchlights:
		if is_instance_valid(q):
			q.queue_free()
	catchlights.clear()
	face_mesh = null
	blink_shape = -1
	blink_shape2 = -1
	blink_time = -1.0
	surface_cache.clear()
	face_idx.clear()
	viseme_shapes.clear()
	model_error = ""
	if index < 0 or index >= MODELS.size():
		push_warning("[model] индекс %d вне диапазона — беру 0" % index)
		index = 0
	var packed: PackedScene = load(MODELS[index])
	if packed == null:
		_model_error("не удалось загрузить " + MODELS[index])
		return
	var inst: Node = packed.instantiate()
	if not (inst is Node3D):
		if inst != null:
			inst.queue_free()
		_model_error("сцена модели не Node3D: " + MODELS[index])
		return
	model_index = index
	avatar = inst as Node3D
	avatar_root.add_child(avatar)
	_normalize(avatar)
	_build_surface_cache(avatar)
	_refresh_look()
	_attach_led(avatar)
	_collect_fade_materials()
	_find_face_mesh(avatar)
	_setup_face(avatar)
	# Блики в глазах — ПОСЛЕ _setup_face: там заполняются face_sk/eye_l/eye_r.
	_attach_catchlights(avatar)
	_relax_arms()
	_apply_camera(index)
	_apply_window_alpha()
	gaze_mode = "camera"
	gaze_wait = randf_range(2.0, 6.0)
	gaze_init = false
	avatar_root.rotation.y = 0.0
	title_text = TITLES[index] if index < TITLES.size() else ""
	_update_hint()
	# Модель появилась — область захвата мыши считаем заново по её габаритам.
	passthrough_dirty = true
	# ... и замеряем реально отрисованную фигуру: габариты скиннед-меша не годятся.
	_schedule_content_measure(true)

func _model_error(text: String) -> void:
	# Провал загрузки не должен оставлять приложение невидимым и молчащим:
	# показываем ошибку в UI и оставляем окно перехватывающим мышь.
	push_error("[model] " + text)
	model_error = text
	fade_mats.clear()
	avatar = null
	face_mesh = null
	led_ring = null
	led_mat = null
	led_label = null
	led_snow = null
	led_torus = null
	win_visible = true
	win_alpha = 1.0
	_apply_window_alpha()
	_apply_passthrough(true)
	_update_hint()

func _apply_camera(index: int) -> void:
	camera.rotation = Vector3.ZERO
	if index < 0 or index >= CAM_RANGES.size():
		push_warning("[camera] нет диапазона для модели %d — беру дефолтный" % index)
		cam_min = 1.0
		cam_max = 5.5
		cam_step = 0.25
		camera.position = CAM_DEFAULT
		return
	if index == PORTRAIT_MODEL:
		var head_y := 1.58
		if face_sk != null and head_bone >= 0:
			head_y = face_sk.get_bone_global_pose(head_bone).origin.y
		camera.position = Vector3(0.0, head_y + 0.05, PORTRAIT_DIST)
		# Владелец смотрит на Кару только в максимальном приближении: масштаб
		# зафиксирован. Отдаление запрещено (cam_max = база — колесо вниз ничего
		# не делает), приблизить можно вдвое глубже прежнего предела: база 0,28,
		# минимум 0,16 (шаг 0,03).
		cam_min = PORTRAIT_DIST
		cam_max = PORTRAIT_DIST
		cam_step = 0.03
		cam_min_zoom = 0.16
		return
	var rng := CAM_RANGES[index]
	cam_min = rng.x
	cam_max = rng.y
	cam_step = rng.z
	cam_min_zoom = rng.x
	camera.position = CAM_DEFAULT

func _apply_window_scale(center: bool = true) -> void:
	"""Ставит размер окна аватара по масштабу (600×900 × window_scale).

	center=false — при загрузке (позицию потом задаст _place_window/центр);
	center=true — при смене на лету: держим центр окна на месте и клампим в экран.
	"""
	if DisplayServer.get_screen_count() == 0:
		return
	var base := Vector2i(600, 900)
	var target := Vector2i(
		int(round(base.x * window_scale)), int(round(base.y * window_scale))
	)
	if DisplayServer.window_get_size() == target:
		return
	var pos := DisplayServer.window_get_position()
	var old_size := Vector2(DisplayServer.window_get_size())
	DisplayServer.window_set_size(target)
	if center:
		# Держим центр окна на месте, но не даём большому окну уехать за экран:
		# если новое окно выше экрана — прижимаем его верх к верху экрана
		# (лицо в портрете в верхней части — оно остаётся в кадре), если шире —
		# центрируем по горизонтали.
		var tpos := Vector2(pos) + (old_size - Vector2(target)) / 2.0
		var scr := DisplayServer.window_get_current_screen()
		if scr < 0 or scr >= DisplayServer.get_screen_count():
			scr = 0
		var bounds := DisplayServer.screen_get_usable_rect(scr)
		if target.y > bounds.size.y:
			tpos.y = bounds.position.y
		else:
			tpos.y = clampf(tpos.y, bounds.position.y, bounds.end.y - target.y)
		if target.x > bounds.size.x:
			tpos.x = bounds.position.x + (bounds.size.x - target.x) / 2.0
		else:
			tpos.x = clampf(tpos.x, bounds.position.x, bounds.end.x - target.x)
		_place_window(tpos)
	passthrough_dirty = true
	_schedule_content_measure(true)

func _handle_view_hotkey(ev: InputEventKey) -> bool:
	"""Оформление аватара с клавиатуры: G — стиль, -/= — бледность, [/] — яркость.

	Одна функция на оба окна: зовётся из _unhandled_input окна аватара и из
	окна чата (когда поле ввода не в фокусе) — раньше клавиши жили только в
	окне аватара и «не работали», пока фокус в другом окне (жалоба 18.12.2026).
	После изменения окно сообщает ядру (avatar_view), чтобы settings.json и
	вкладка «Аватар» в «Настройках…» видели правду.
	"""
	match ev.keycode:
		KEY_G:
			android_mode = not android_mode
			_refresh_look()
			_save_settings()
			_push_view_to_core()
			return true
		KEY_MINUS:
			if ev.ctrl_pressed:
				# В окне чата Ctrl+- меняет шрифт (_chat_window_input);
				# бледность здесь трогать нельзя — было двойное срабатывание.
				return false
			pale_mix = maxf(pale_mix - 0.05, 0.0)
			_refresh_look()
			_save_settings()
			_update_hint()
			_push_view_to_core()
			return true
		KEY_EQUAL:
			if ev.ctrl_pressed:
				# Ctrl+= — шрифт чата, а не бледность.
				return false
			pale_mix = minf(pale_mix + 0.05, 1.0)
			_refresh_look()
			_save_settings()
			_update_hint()
			_push_view_to_core()
			return true
		KEY_BRACKETLEFT:
			light_scale = maxf(light_scale - 0.08, 0.25)
			_apply_light_scale()
			_save_settings()
			_push_view_to_core()
			return true
		KEY_BRACKETRIGHT:
			light_scale = minf(light_scale + 0.08, 1.2)
			_apply_light_scale()
			_save_settings()
			_push_view_to_core()
			return true
	return false

func _push_view_to_core() -> void:
	"""Окно изменило оформление — сказать ядру: settings.json и вкладка «Аватар»."""
	_send_to_core({
		"type": "avatar_view",
		"view": {
			"brightness": light_scale,
			"pale": pale_mix,
			"scale": window_scale,
			"android": android_mode,
		},
	})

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
	env.glow_intensity = 0.55
	env.glow_bloom = 0.05
	env.glow_hdr_threshold = 1.05
	env.glow_blend_mode = Environment.GLOW_BLEND_MODE_ADDITIVE

func _load_settings() -> void:
	# Двухслойно: дефолты из res:// (только чтение), поверх — пользовательский user://.
	var cfg := ConfigFile.new()
	if cfg.load(SETTINGS_PATH) != OK:
		push_warning("[settings] дефолты %s не найдены — работаю со встроенными значениями" % SETTINGS_PATH)
	var user := ConfigFile.new()
	if user.load(USER_SETTINGS_PATH) == OK:
		for section: String in user.get_sections():
			for key: String in user.get_section_keys(section):
				cfg.set_value(section, key, user.get_value(section, key))
	light_scale = clampf(float(cfg.get_value("view", "light_scale", light_scale)), 0.25, 1.2)
	pale_mix = clampf(float(cfg.get_value("view", "pale_mix", pale_mix)), 0.0, 1.0)
	# Масштаб окна аватара — ДО _place_window, чтобы клампинг позиции считался
	# по настоящему размеру окна.
	window_scale = clampf(float(cfg.get_value("view", "window_scale", window_scale)), 0.8, 2.5)
	android_mode = bool(cfg.get_value("view", "android_mode", android_mode))
	_apply_window_scale(false)
	if str(cfg.get_value("view", "ui_mode", ui_mode)) == "manual":
		ui_mode = "manual"
	var m := int(cfg.get_value("view", "model", saved_model))
	if m >= 0 and m < MODELS.size():
		saved_model = m
	# Размер шрифта чата: мусор (строка, null) игнорируем и оставляем дефолт.
	var fs: Variant = cfg.get_value("view", "chat_font_size", chat_font_size)
	if fs is float or fs is int:
		chat_font_size = clampi(int(fs), CHAT_FONT_MIN, CHAT_FONT_MAX)
	# Тема окна: только известные ключи, мусор — тёмная.
	var th := str(cfg.get_value("view", "chat_theme", chat_theme))
	if CHAT_THEMES.has(th):
		chat_theme = th
	# Размер окна диалога, выбранный владельцем. Мусор/меньше минимума — дефолт
	# (432×560), больше 4000 — обрезаем: окно всё равно подгонится под экран.
	var cs: Variant = cfg.get_value("view", "chat_size", chat_size)
	if cs is Vector2i:
		chat_size = Vector2i(
			clampi((cs as Vector2i).x, 360, 4000),
			clampi((cs as Vector2i).y, 420, 4000)
		)
	_apply_chat_font()
	_apply_chat_theme()
	if cfg.has_section_key("view", "window_pos"):
		_place_window(cfg.get_value("view", "window_pos", Vector2.ZERO))

func _save_settings() -> void:
	if not settings_writes:
		return
	var cfg := ConfigFile.new()
	# res:// в экспортированной сборке только для чтения — пишем в user://.
	cfg.set_value("view", "light_scale", light_scale)
	cfg.set_value("view", "pale_mix", pale_mix)
	cfg.set_value("view", "window_scale", window_scale)
	cfg.set_value("view", "android_mode", android_mode)
	cfg.set_value("view", "ui_mode", ui_mode)
	cfg.set_value("view", "model", model_index)
	cfg.set_value("view", "chat_font_size", chat_font_size)
	cfg.set_value("view", "chat_theme", chat_theme)
	cfg.set_value("view", "chat_size", chat_size)
	# В headless-прогоне (оконные проверки запускают сцену без экрана) позиции у
	# окна нет: писать туда (0,0) нельзя — это затирает настоящее место Кары.
	if DisplayServer.get_screen_count() > 0:
		cfg.set_value("view", "window_pos", Vector2(DisplayServer.window_get_position()))
	var err := cfg.save(USER_SETTINGS_PATH)
	if err != OK:
		push_warning("[settings] не удалось сохранить %s (код %d)" % [USER_SETTINGS_PATH, err])

func _place_window(pos: Vector2) -> void:
	if DisplayServer.get_screen_count() == 0:
		return
	_placed_from_settings = true
	var size := Vector2(DisplayServer.window_get_size())
	# Экран по умолчанию — тот, на котором окно сейчас, а не всегда нулевой.
	var target := DisplayServer.window_get_current_screen()
	if target < 0 or target >= DisplayServer.get_screen_count():
		target = 0
	for i in DisplayServer.get_screen_count():
		var rr := DisplayServer.screen_get_usable_rect(i)
		if rr.has_point(pos + size * 0.5):
			target = i
			break
	# Клампим позицию в рабочую область выбранного экрана.
	var bounds := DisplayServer.screen_get_usable_rect(target)
	var clamped := Vector2(
		clampf(pos.x, bounds.position.x - size.x + 140.0, bounds.end.x - 140.0),
		clampf(pos.y, bounds.position.y, bounds.end.y - 140.0)
	)
	# Окно больше экрана (масштаб > ~150%): прижимаем верх к верху экрана и
	# центрируем по горизонтали — иначе сохранённая позиция уводила лицо за кадр.
	if size.y > bounds.size.y:
		clamped.y = bounds.position.y
	if size.x > bounds.size.x:
		clamped.x = bounds.position.x + (bounds.size.x - size.x) / 2.0
	DisplayServer.window_set_position(Vector2i(clamped))
	passthrough_dirty = true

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
	if v:
		# «Показать» обязано вернуть окно, даже если его свернули снаружи
		# (Win+D, кнопка в панели задач): иначе окно остаётся свёрнутым, а
		# приложение считает, что Кару показало.
		_restore_os_window()
	if win_visible == v:
		_report_visibility()
		return
	win_visible = v
	if not v:
		autohide_wait = -1.0
	_report_visibility()

# --- видимость окна для ОС и для ядра -------------------------------------

func _os_window_minimized() -> bool:
	# В headless-прогоне (оконные проверки запускают сцену без экрана) окна нет
	# вовсе: screen_count == 0, а режим окна движок отдаёт как «свёрнуто».
	# Выдумывать состояние minimized в этом случае нельзя.
	if DisplayServer.get_screen_count() == 0:
		return false
	return DisplayServer.window_get_mode() == DisplayServer.WINDOW_MODE_MINIMIZED

func _window_shown_now() -> bool:
	# «Показано» с точки зрения человека: Кара на экране и окно не свёрнуто.
	# Именно от этого зависит смысл команды toggle (трей и Ctrl+Alt+K).
	return win_visible and not _os_window_minimized()

func _want_shown() -> bool:
	return win_visible or pinned or drag_mode

func _ensure_on_top(force: bool = false) -> void:
	# Жалоба владельца 09.11: «Кара прячется за окна». Windows умеет оставить
	# окну стиль WS_EX_TOPMOST (в exstyle бит 0x8 стоит), но ВЫНЕСТИ его из
	# верхней полосы Z-порядка — после показа/скрытия, смены формы окна
	# (SetWindowRgn у passthrough), перерисовки со сдвигом и Win+D. Тогда окно
	# визуально уходит под чужие окна, хотя флаг «поверх всех» установлен.
	# Вернуть его наверх может только новый SetWindowPos(HWND_TOPMOST), а в Godot
	# это повторная установка флага ALWAYS_ON_TOP: у Window её set_flag глушит
	# повторы («значение не изменилось»), поэтому идём в DisplayServer напрямую —
	# там вызова нет раннего возврата, и каждый вызов переставляет окно наверх.
	if topmost_paused:
		# Ядро держит паузу, пока открыто меню трея (его всплывающее окно иначе
		# уходит под наш всегда-сверху аватар): поднимать окно нельзя ни по
		# таймеру, ни после перерисовки/разворота.
		return
	if not force and chat_win != null and chat_win.visible and DisplayServer.window_is_focused(chat_win.get_window_id()):
		# Повторный SetWindowPos у Godot идёт без SWP_NOACTIVATE (в исходнике
		# движка флаг добавляется только для NO_FOCUS/POPUP-окон): пока владелец
		# печатает в окне чата, отбирать у него фокус нельзя — отложим до
		# следующей проверки.
		return
	DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_ALWAYS_ON_TOP, true)
	topmost_reasserts += 1
	topmost_wait = TOPMOST_CHECK_S

func _set_topmost_enabled(enabled: bool) -> void:
	# «Поверх всех» — сразу для ВСЕХ своих окон: и аватар, и окно чата. Меню
	# трея — обычное всплывающее окно Windows (#32768), и любое наше topmost-окно
	# его перекроет, поэтому пауза снимает флаг у обоих.
	DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_ALWAYS_ON_TOP, enabled)
	if chat_win != null:
		chat_win.always_on_top = enabled

func _restore_os_window() -> void:
	# Главное окно Godot нельзя ни спрятать, ни показать средствами Window
	# («Can't change visibility of main window» — окно без родителя; в
	# DisplayServer метода «скрыть окно» нет вовсе), но его МОЖНО развернуть:
	# свёрнутое окно сама команда show не возвращает.
	if _os_window_minimized():
		DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_WINDOWED)
		passthrough_dirty = true
		_schedule_content_measure()
	# Разворачивание — это ShowWindow со своей сменой Z-порядка: без свежего
	# SetWindowPos окно может остаться вне верхней полосы.
	_ensure_on_top(true)

func _chat_window_forward() -> void:
	# Окно чата вытащить вперёд ЦЕЛИКОМ. Владелец (15.11.2026): вопрос показан,
	# а окно чата осталось свёрнутым (Win+D, кнопка в панели задач) — кнопки
	# «Разрешить»/«Отмена» в свёрнутом окне недостижимы. move_to_foreground
	# свёрнутое окно не разворачивает, поэтому сначала window_set_mode, потом
	# мигаем в панели задач (request_attention — когда Windows не отдал фокус
	# сразу) и забираем фокус окну: последним шагом _confirm_show фокус получает
	# уже не главное окно, а окно чата с вопросом.
	if chat_win == null:
		return
	var wid := chat_win.get_window_id()
	if DisplayServer.get_screen_count() > 0 and wid != 0 \
			and DisplayServer.window_get_mode(wid) == DisplayServer.WINDOW_MODE_MINIMIZED:
		DisplayServer.window_set_mode(wid, DisplayServer.WINDOW_MODE_WINDOWED)
	chat_win.request_attention()
	chat_win.grab_focus()

func _undo_stray_minimize() -> void:
	# Пока Кара скрыта, сворачивание (Win+D, кнопка в панели задач) не должно
	# оставлять окно «свёрнутым и невидимым» — именно в это состояние владелец
	# и попал утром 08.11. Скрытое состояние держим согласованным: окно
	# возвращаем в обычный режим, Кара остаётся скрытой и возвращаемой.
	if _os_window_minimized():
		DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_WINDOWED)

func _send_to_core(payload: Dictionary) -> void:
	# Один путь наружу: тестовая сцена подменяет отправку (visibility_send_callable),
	# в обычной работе сообщение уходит в сокет. Так у проверок видно и
	# visibility, и режим окна — без живого моста.
	if visibility_send_callable.is_valid():
		visibility_send_callable.call(payload)
	elif ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
		ws.send_text(JSON.stringify(payload))

func _report_visibility(force: bool = false) -> void:
	var state := "hidden"
	if _want_shown():
		# Свёрнутое окно — отдельное состояние: Кара должна быть на экране, но
		# система её свернула. Ядро и трей увидят «Показать».
		state = "minimized" if _os_window_minimized() else "shown"
	if state == visibility_state and not force:
		return
	visibility_state = state
	print("[window] visibility: " + state)
	_send_to_core({"type": "visibility", "state": state})

func _report_ui_mode() -> void:
	# Режим окна живёт в настройках ядра (вкладка «Общие»): сюда он приходит
	# командой mode, а смена клавишей M уходит обратно — иначе «Настройки…»
	# показывали бы неправду и вернули прежний режим при следующем старте.
	print("[window] mode: " + ui_mode)
	_send_to_core({"type": "avatar_mode", "mode": ui_mode})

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
	_report_ui_mode()

func _autohide_blocked() -> bool:
	# Автоскрытие молчит, пока Кара не в покое: идёт речь (в том числе если ядро
	# уже прислало idle, а звук ещё звучит — иначе при длинном ответе окно
	# закрывается, пока владелец ещё читает) или висит вопрос подтверждения.
	if bridge_state != "idle" or speech_active:
		return true
	return confirm_hold

func _update_window_fade(delta: float) -> void:
	if autohide_wait >= 0.0:
		# Отсчёт идёт ТОЛЬКО в покое (см. _autohide_blocked). Задержка — 4 секунды,
		# как просил владелец; при переходе в thinking/talking таймер сбрасывается
		# в _apply_state.
		if not _autohide_blocked():
			autohide_wait -= delta
		if autohide_wait <= 0.0:
			autohide_wait = -1.0
			if ui_mode == "dialog" and not _autohide_blocked():
				_set_win_visible(false)
				_update_hint()
	var target := 1.0 if (win_visible or pinned or drag_mode) else 0.0
	if win_alpha != target:
		var was := win_alpha
		win_alpha = move_toward(win_alpha, target, delta / maxf(fade_seconds, 0.05))
		if (was <= 0.0) != (win_alpha <= 0.0):
			_apply_passthrough(win_alpha > 0.0)
			if win_alpha > 0.0:
				# Окно только что стало видимым: фигура могла сместиться (зум,
				# смена модели) — обновляем замер области.
				_restore_os_window()
				_schedule_content_measure()
		_apply_window_alpha()
	# Затухание дошло до нуля — Кара скрыта (погашена и мышь сквозь). Отдельно
	# следим, чтобы система не свернула скрытое окно: свёрнутое+невидимое окно
	# вернуть было нечем — это и случилось утром 08.11.
	if win_alpha <= 0.001 and target == 0.0:
		_undo_stray_minimize()
		_report_visibility()

func _apply_window_alpha() -> void:
	var vis := win_alpha > 0.001
	hint.modulate.a = win_alpha
	# Подсказка — не часть гашения окна: раньше она включалась здесь безусловно,
	# и после цикла «затухание → показ» на экране оставался висеть её старый
	# текст вместо пустоты (F1 больше не выключал её по-настоящему).
	hint.visible = vis and (hint_shown or not model_error.is_empty())
	backdrop.modulate.a = win_alpha
	if avatar != null:
		avatar.visible = vis
	for q: MeshInstance3D in catchlights:
		if is_instance_valid(q):
			q.visible = vis
	for m: Variant in fade_mats.keys():
		_set_fade_alpha(m as Material, win_alpha)

func _apply_passthrough(block: bool) -> void:
	var changed := passthrough_block != block
	passthrough_block = block
	passthrough_dirty = true
	_update_passthrough()
	if changed:
		# Смена «ловлю мышь / пропускаю» — тоже повод перерисовать окно: при
		# скрытии Кары система иначе оставляет на экране куски прежнего кадра.
		_force_repaint()

func _update_passthrough() -> void:
	# Пересчитывается не каждый кадр, а по флагу passthrough_dirty:
	# смена видимости, зума, позиции окна или режима перетаскивания.
	passthrough_dirty = false
	var poly := PackedVector2Array()
	if not model_error.is_empty():
		# Модель не загрузилась — окно должно оставаться полностью интерактивным.
		poly = PackedVector2Array()
	elif drag_mode:
		# В режиме перетаскивания ловим мышь всем окном.
		poly = PackedVector2Array()
	elif backdrop.visible or hint_shown:
		# Подложка/подсказка — полноэкранные наложения, а SetWindowRgn обрезает
		# и отрисовку тоже: в этих режимах ловим (и рисуем) окно целиком.
		poly = PackedVector2Array()
	else:
		if not passthrough_block:
			# Окно скрыто: форма из трёх точек вне окна — мышь проходит сквозь
			# (на Windows это SetWindowRgn). Флаг WINDOW_FLAG_MOUSE_PASSTHROUGH
			# для этого не годится: проверено на 4.7.2 — он не выставляет
			# WS_EX_TRANSPARENT ни одному окну процесса.
			#
			# Меняем форму только здесь и только при скрытии/показе: смену формы
			# Windows не перерисовывает сам, поэтому ниже вызываем _force_repaint.
			poly = PackedVector2Array([Vector2(-100, -100), Vector2(-98, -100), Vector2(-100, -98)])
		else:
			poly = _region_poly()
	# Последняя отправленная область: нужна проверкам и диагностике (ровно то,
	# что ушло в SetWindowRgn). Поведение не меняется.
	var changed := poly != passthrough_poly
	passthrough_poly = poly
	DisplayServer.window_set_mouse_passthrough(poly)
	if changed and not drag_mode and not drag_active:
		# Область действительно изменилась (загрузка модели, зум) — просим
		# систему перерисовать окно, иначе останутся старые пиксели.
		_force_repaint()


func _region_poly() -> PackedVector2Array:
	var r := _silhouette_rect()
	return PackedVector2Array([
		r.position,
		Vector2(r.end.x, r.position.y),
		r.end,
		Vector2(r.position.x, r.end.y),
	])


func _force_repaint() -> void:
	# Сдвиг на пиксель и обратно: Windows перерисовывает окно целиком, иначе
	# SetWindowRgn оставляет на экране куски прежнего кадра («хвост причёски»
	# при исчезании Кары).
	var pos := DisplayServer.window_get_position()
	DisplayServer.window_set_position(pos + Vector2i(1, 0))
	DisplayServer.window_set_position(pos)
	# Передвижение окна — ещё один повод потерять верхнюю полосу Z-порядка.
	_ensure_on_top()


func _schedule_content_measure(invalidate: bool = false) -> void:
	# Замер читает кадр с GPU: делаем это не каждый кадр, а по событию — и не
	# чаще раза в секунду (CONTENT_MEASURE_MIN_GAP). Шесть поводов замера
	# (зум, показ окна, разворот, смена модели) в момент показа складывались в
	# несколько полных readback подряд — это заметный микрофриз (аудит task-128).
	if invalidate:
		content_rect = Rect2()
	var wait := CONTENT_MEASURE_DELAY
	if content_measure_last_ms > 0:
		var since := float(Time.get_ticks_msec() - content_measure_last_ms) / 1000.0
		if since < CONTENT_MEASURE_MIN_GAP:
			wait = maxf(wait, CONTENT_MEASURE_MIN_GAP - since)
	content_measure_wait = wait


func _measure_content_rect() -> void:
	if content_measuring or avatar == null or not avatar.visible or win_alpha < 0.5:
		return
	content_measuring = true
	await RenderingServer.frame_post_draw
	content_measuring = false
	if avatar == null or not avatar.visible or win_alpha < 0.5:
		return
	# Отмечаем время чтения кадра: троттлинг в _schedule_content_measure.
	content_measure_last_ms = Time.get_ticks_msec()
	var img := get_viewport().get_texture().get_image()
	if img == null:
		return
	var used := Rect2(img.get_used_rect())
	if used.size.x <= 0.0 or used.size.y <= 0.0:
		return
	var win_size := Vector2(DisplayServer.window_get_size())
	used = used.grow(CONTENT_MARGIN).intersection(Rect2(Vector2.ZERO, win_size))
	if used.size.x * used.size.y < win_size.x * win_size.y * CONTENT_MIN_AREA:
		return
	if used == content_rect:
		return
	content_rect = used
	passthrough_dirty = true


func _silhouette_rect() -> Rect2:
	# Область окна, которую занимает Кара. Координаты локальные для окна:
	# на Windows window_set_mouse_passthrough идёт в SetWindowRgn, который ждёт
	# координаты клиентской области.
	#
	# ВАЖНО: SetWindowRgn обрезает не только ввод, но и отрисовку. Ошибка в
	# прямоугольнике = обрезанная Кара. Именно это и произошло: расчёт по
	# габаритам скиннед-меша (bind-поза) давал 2272x4623 px при реальных
	# 500x740 — прямоугольник падал в «безопасные» 70% окна и срезал по 40 px
	# с боков и 135 px снизу. Поэтому основной источник — замер отрисованных
	# пикселей, а при любой неопределённости отдаём окно целиком.
	var win_size := Vector2(DisplayServer.window_get_size())
	var full := Rect2(Vector2.ZERO, win_size)
	var measured := content_rect
	if measured.size.x > 0.0 and measured.size.y > 0.0:
		if hint.visible:
			# Подсказка — часть того же окна, отрезать её нельзя.
			measured = measured.merge(Rect2(hint.position, hint.size).grow(8.0))
		measured = measured.intersection(full)
		if measured.size.x >= win_size.x * 0.15 and measured.size.y >= win_size.y * 0.15:
			return measured
	var cam := get_viewport().get_camera_3d()
	if cam == null or avatar == null:
		return full
	var aabb := _combined_aabb(avatar)
	if aabb.size.length() <= 0.0:
		return full
	var min_p := Vector2(INF, INF)
	var max_p := Vector2(-INF, -INF)
	for i in 8:
		var point: Vector3 = avatar.global_transform * aabb.get_endpoint(i)
		if cam.is_position_behind(point):
			return full
		var projected := cam.unproject_position(point)
		if not (is_finite(projected.x) and is_finite(projected.y)):
			return full
		min_p = min_p.min(projected)
		max_p = max_p.max(projected)
	var rect := Rect2(min_p, max_p - min_p).grow(16.0)
	if hint.visible:
		rect = rect.merge(Rect2(hint.position, hint.size).grow(8.0))
	rect = rect.intersection(full)
	if rect.size.x < win_size.x * 0.15 or rect.size.y < win_size.y * 0.15:
		return full
	return rect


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
				# Mipmap'ы для albedo: у TGA-импорта их нет, а рендер идёт в 2× и
				# опускается в окно — без мипов кожа и волосы шиммерят (18.12.2026).
				var base_tex := _mipmapped(tex)
				sm.set_shader_parameter("base_tex", base_tex if base_tex != null else white_tex)
				sm.set_shader_parameter("base_tint", src_std.albedo_color)
				sm.set_shader_parameter("pale_mix", pale_mix)
				# Рельеф и блеск из соседних карт модели: f001_head_normal +
				# f001_head_specular (и body_*). Сопоставление по имени albedo —
				# текстуры лежат рядом с fbx и именуются префиксом поверхности.
				var norm_tex := _sibling_texture(tex, "normal")
				var spec_tex := _sibling_texture(tex, "specular")
				sm.set_shader_parameter("normal_tex", norm_tex if norm_tex != null else neutral_normal_tex)
				sm.set_shader_parameter("spec_tex", spec_tex if spec_tex != null else black_tex)
				surface_cache.append([mi, s, sm])

func _sibling_texture(albedo: Texture2D, suffix: String) -> Texture2D:
	# Ищет рядом с albedo текстуру с тем же префиксом и другим суффиксом:
	# «f001_head_color» → «f001_head_normal». Без карты вернёт null — шейдер
	# получит white_tex и рендер останется прежним (безопасно для любых моделей).
	if albedo == null:
		return null
	var path := albedo.resource_path
	if path.is_empty() or not path.contains("."):
		return null
	var dot := path.rfind(".")
	var base := path.substr(0, dot)
	for candidate in _suffix_candidates(base, suffix):
		if ResourceLoader.exists(candidate, "Texture2D"):
			var loaded := load(candidate) as Texture2D
			if loaded is ImageTexture or loaded is CompressedTexture2D:
				var fixed := _mipmapped(loaded)
				if fixed != null:
					return fixed
			return loaded
	return null

func _mipmapped(tex: Texture2D) -> Texture2D:
	"""Копия текстуры с mipmap'ами (у TGA-импорта их нет: mipmaps/generate=false).

	Нужна для albedo, normal и specular: при рендере 2× и отдалении без мипов
	кожа и волосы «кипят» мелким шиммером, а нормаль шумит между отсчётами.
	Текстуры с мипами уже — возвращаем как есть; null/битую — тоже (шёфер
	подставит white_tex / сам решит).
	"""
	if tex == null:
		return null
	if not (tex is ImageTexture or tex is CompressedTexture2D):
		return tex
	var img := tex.get_image()
	if img == null or img.is_empty():
		return tex
	if img.has_mipmaps():
		return tex
	img.convert(Image.FORMAT_RGBA8)
	img.generate_mipmaps()
	var fixed := ImageTexture.create_from_image(img)
	fixed.resource_name = tex.resource_name
	return fixed

func _suffix_candidates(base: String, suffix: String) -> Array[String]:
	# Префикс albedo может называться _color, _diffuse, _albedo — все варианты.
	var out: Array[String] = []
	for alias in ["_color", "_diffuse", "_albedo", "_base"]:
		var stem := base
		if stem.to_lower().ends_with(alias):
			stem = stem.substr(0, stem.length() - alias.length())
		out.append("%s_%s.tga" % [stem, suffix])
		out.append("%s_%s.png" % [stem, suffix])
	return out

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
		var fi := _find_shape_index(mesh, FACE_NAMES[key])
		if fi >= 0:
			face_idx[key] = fi
	# Виземы заполняем по имени в слоты 0..N-1: если морфа нет, слот остаётся -1
	# и индексы остальных не сдвигаются (иначе артикуляция врёт).
	viseme_shapes.resize(VISEME_NAMES.size())
	viseme_shapes.fill(-1)
	for i in VISEME_NAMES.size():
		var vi := _find_shape_index(mesh, VISEME_NAMES[i])
		if vi >= 0:
			viseme_shapes[i] = vi
	_pick_emotions()

func _find_shape_index(mesh: ArrayMesh, shape_name: String) -> int:
	for i in mesh.get_blend_shape_count():
		if mesh.get_blend_shape_name(i) == shape_name:
			return i
	return -1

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

func _arm_speech(words: Array, append: bool = false) -> void:
	# Голос играет потоком, поэтому слова приходят порциями. append = true значит
	# «дополни текущую речь»: список только растёт, таймлайн (speech_t0) и курсор
	# (word_cur) не трогаем — t по-прежнему секунды от начала аудио фразы.
	var incoming: Array = []
	for item: Variant in words:
		if item is Dictionary:
			incoming.append({
				"t": float(item.get("t", 0.0)),
				"d": float(item.get("d", 0.0)),
				"w": str(item.get("w", "")),
			})
	if incoming.is_empty():
		if append:
			# Мусорная порция не должна обрывать уже играющую речь.
			return
		# Пустой или мусорный список (не словари) не должен оставлять речь
		# активной: _animate_mouth обращался к speech_words[0] и каждый кадр
		# сыпал «Index out of bounds», пока не истечёт старая длительность.
		speech_words.clear()
		speech_active = false
		speech_total = 0.0
		return
	# Ветку выбираем по speech_words, а не по speech_active: окно гасит флаг через
	# 0,3 с после конца слов, и порция, пришедшая в этот зазор, не должна якорить
	# таймлайн заново.
	if append and not speech_words.is_empty():
		# Порция может относиться к НОВОЙ фразе: ядро оговорилось и прислало
		# append=true на новом аудио. Её слова идут с t≈0, совпадают по t с уже
		# известными и молча отбрасывались как дубли — рот оставался на прошлом
		# таймлайне. Признак новой фразы: порция НЕ продвигает таймлайн (все t не
		# больше последнего известного) И мы уже ушли вперёд её слов больше чем на
		# 0,3 с (тот же зазор, что у конца речи). Так обычная досылка «в срок» и
		# повтор порции ядром по-прежнему не переякоривают часы.
		var known := {}
		var last_t := 0.0
		for item: Dictionary in speech_words:
			known[float(item["t"])] = true
			last_t = maxf(last_t, float(item["t"]))
		var new_max := 0.0
		for item: Dictionary in incoming:
			new_max = maxf(new_max, float(item["t"]))
		var elapsed_now := float(Time.get_ticks_usec() - speech_t0) / 1000000.0
		if new_max <= last_t and elapsed_now > new_max + 0.3:
			# Новая фраза: заменяем список и якорим часы заново.
			append = false
		else:
			for item: Dictionary in incoming:
				if known.has(float(item["t"])):
					continue    # дубль по t: ту же порцию ядро может повторить
				speech_words.append(item)
				known[float(item["t"])] = true
			speech_words.sort_custom(func(a, b): return float(a["t"]) < float(b["t"]))
			var tail: Dictionary = speech_words[speech_words.size() - 1]
			speech_total = float(tail["t"]) + float(tail["d"])
			# word_cur не сбрасываем: список только растёт, курсор остаётся валидным.
			speech_active = true
			return
	speech_words.clear()
	speech_words.append_array(incoming)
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

func _word_index_at(pos: float) -> int:
	# Номер слова, которое звучит в позиции pos (список отсортирован по t).
	if speech_words.is_empty():
		return 0
	var idx := 0
	for i in speech_words.size():
		if float(speech_words[i]["t"]) <= pos:
			idx = i
	return idx

func _sync_speech_clock(at: float, snap: bool) -> void:
	# Часы речи должны идти по РЕАЛЬНОМУ звуку. Ядро может сообщить положение в
	# аудио («at», секунды от начала фразы) на момент отправки сообщения; поле
	# необязательное, без него поведение прежнее.
	#
	# Почему это нужно: окно якорило речь на момент ПРИХОДА сообщения, а звук
	# начинается позже — рабочий поток PortAudio открывает поток, пишет первый
	# блок (0,1 с) и только потом звук доходит до колонок через буфер устройства.
	# Живой замер на этой машине: открытие+старт 0,012 с, первая запись блока
	# 0,127 с, буфер PortAudio 0,182 с — итого губы уходили вперёд на ~0,3 с на
	# ВСЕЙ фразе (жалоба владельца «мимика не совпадает с озвучкой»).
	#
	# snap = true (первое сообщение фразы): ставим часы ровно по метке.
	# snap = false (порция досылки слов): правим только заметный уход — иначе
	# дрожь моста двигала бы губы на каждом сообщении.
	var now := Time.get_ticks_usec()
	var current := float(now - speech_t0) / 1000000.0
	var delta := at - current
	if not snap and absf(delta) < LIPSYNC_RESYNC_S:
		return
	speech_t0 = now - int(at * 1000000.0)
	# Курсор подтягиваем к новому положению: при сдвиге назад он иначе остался бы
	# на слове, до которого звук ещё не дошёл.
	word_cur = _word_index_at(at)
	lipsync_shift_s = delta
	lipsync_resyncs += 1

func _animate_mouth(delta: float) -> void:
	if face_mesh == null or viseme_shapes.is_empty():
		return
	var slot := 0
	var amp := 0.0
	var talking := bridge_state == "talking"
	# not speech_words.is_empty() — вторая линия защиты: активная речь с пустым
	# списком слов означает мусорные words, а не речь.
	if speech_active and talking and not speech_words.is_empty():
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
					# Последняя артикуляция: в паузе рот держит её и мягко отпускает.
					mouth_last_slot = slot
					mouth_last_amp = amp
					mouth_gap_s = 0.0
			else:
				# Пауза между словами: короткую держим — иначе дёрганье (жалоба
				# владельца была именно на него), а на длинной рот обязан
				# ЗАКРЫТЬСЯ. Иначе «липсинк работает в паузах»: рот продолжал
				# артикулировать, когда звука нет (жалоба 03.12.2026, замер
				# scripts/test_lipsync_pause.gd показывал 0,197 вместо ~0).
				mouth_gap_s += delta
				if mouth_gap_s > MOUTH_HOLD_S:
					slot = 0
					amp = 0.0
				elif mouth_last_amp > 0.02:
					slot = mouth_last_slot
					amp = mouth_last_amp * exp(-MOUTH_GAP_DECAY * mouth_gap_s)
		elif elapsed < float(speech_words[0]["t"]):
			# До первого слова новой фразы — то же самое: короткий стык держим,
			# длинную паузу закрываем.
			mouth_gap_s += delta
			if mouth_gap_s > MOUTH_HOLD_S:
				slot = 0
				amp = 0.0
			elif mouth_last_amp > 0.02:
				slot = mouth_last_slot
				amp = mouth_last_amp * exp(-MOUTH_GAP_DECAY * mouth_gap_s)
	elif talking and speech_words.is_empty():
		# Общая «болтовня» случайными виземами — ТОЛЬКО когда временной шкалы
		# слов нет вовсе (например, файловый путь без слов). Пока в списке есть
		# слова, рот обязан идти по ним: в паузах закрыт, после последнего слова
		# закрыт, при отставании слов закрыт. Иначе Кара «шевелила губами между
		# фразами»: как только speech_active гас или порция слов отставала от
		# звука, управление уходило сюда и рот случайно шлёпал без звука.
		viseme_wait -= delta
		if viseme_wait <= 0.0:
			viseme_wait = randf_range(0.09, 0.16)
			# viseme_idx — номер слота виземы (0..N-1), а не индекс морфа.
			viseme_idx = randi() % viseme_shapes.size()
			viseme_amp = randf_range(0.45, 1.0)
		if viseme_idx >= 0 and viseme_shapes[viseme_idx] >= 0:
			slot = viseme_idx
			amp = viseme_amp
	else:
		# Ни слов, ни права на болтовню — рот закрыт (slot 0 и amp 0 ниже
		# сводят все виземы к нулю).
		viseme_idx = -1
	var k := 1.0 - exp(-14.0 * delta)
	for i in viseme_shapes.size():
		var idx := viseme_shapes[i]
		if idx < 0:
			continue
		var tgt := amp if i == slot else 0.0
		var cur := face_mesh.get_blend_shape_value(idx)
		if absf(cur - tgt) < 0.0015:
			# Уже на цели — не пишем блендшейп каждый кадр.
			continue
		face_mesh.set_blend_shape_value(idx, lerpf(cur, tgt, k))

func _animate_emotion(delta: float) -> void:
	if face_mesh == null or face_idx.is_empty():
		return
	var k := 1.0 - exp(-4.0 * delta)
	for key: String in face_idx:
		var idx := int(face_idx[key])
		var tgt := float(emot_tgt.get(key, 0.0))
		var cur := face_mesh.get_blend_shape_value(idx)
		if absf(cur - tgt) < 0.0015:
			# Эмоция не меняется — запись в морф не нужна.
			continue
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
	var mouse := get_viewport().get_mouse_position()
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
		# Сброс состояния — вне условия blink_shape2: у моделей без правого
		# морфа моргание иначе исчезает навсегда после первого цикла.
		if blink_double:
			blink_double = false
			blink_time = 0.0
		else:
			blink_time = -1.0
			blink_wait = randf_range(2.0, 6.0)
	elif blink_time < 0.0:
		# Ждать следующего моргания можно только между морганиями. Раньше ветка
		# была безусловной: пока blink_time < 0.30 (то есть всё моргание),
		# blink_wait, уже ушедший в минус, снова обнулял blink_time в 0 — и
		# моргание застывало на первом кадре (глаза вечно прикрыты на ~18%,
		# цикла нет вообще).
		blink_wait -= delta
		if blink_wait <= 0.0:
			blink_double = randf() < 0.25
			blink_time = 0.0

func _refresh_look() -> void:
	for entry: Array in surface_cache:
		var mi := entry[0] as MeshInstance3D
		var s := int(entry[1])
		var sm := entry[2] as ShaderMaterial
		sm.set_shader_parameter("pale_mix", pale_mix)
		# Только кожа переключается между андроид-шейдером и исходным
		# материалом. LED-кольцо и бейдж «К» живут в ОБОИХ стилях: раньше
		# прятались вместе с шейдером (led_ring.visible = android_mode) —
		# владелец считал это потерей подсветки при переключении G.
		mi.set_surface_override_material(s, sm if android_mode else null)
		if led_ring != null:
			led_ring.visible = avatar != null

func _attach_catchlights(root_node: Node3D) -> void:
	"""Блики в глазах (catchlight): два маленьких билборда у костей LEye/REye.

	Не свет и не настоящее отражение — дешёвый «отблеск окна» в глазу, который
	vision просил для живости взгляда (18.12.2026: «глаза стеклянные и пустые»).
	Следуют за ОРИГИНОМ кости глаза (не за вращением — взгляд не должен
	утаскивать блик), гаснут при моргании и на затухании окна.
	"""
	if face_sk == null or eye_l < 0 or eye_r < 0:
		return
	var img := Image.create(64, 64, false, Image.FORMAT_RGBA8)
	for y in 64:
		for x in 64:
			var dx := (float(x) - 31.5) / 25.0
			var dy := (float(y) - 31.5) / 25.0
			# Мягкий ореол (квадратичный спад), не «белая точка с резким краем»:
			# vision 18.12.2026 — «идеально круглые белые точки как наклейки».
			var a := clampf(1.0 - sqrt(dx * dx + dy * dy), 0.0, 1.0)
			a = a * a
			img.set_pixel(x, y, Color(0.97, 0.98, 1.0, a * 0.5))
	var tex := ImageTexture.create_from_image(img)
	var mat := StandardMaterial3D.new()
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	mat.albedo_texture = tex
	mat.billboard_mode = BaseMaterial3D.BILLBOARD_ENABLED
	mat.billboard_keep_scale = true
	mat.cull_mode = BaseMaterial3D.CULL_DISABLED
	mat.disable_receive_shadows = true
	for i in 2:
		var q := MeshInstance3D.new()
		var qm := QuadMesh.new()
		qm.size = Vector2(0.0058, 0.0058)
		q.mesh = qm
		q.material_override = mat
		q.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		q.visible = false
		avatar_root.add_child(q)
		catchlights.append(q)
	_update_catchlights()

func _update_catchlights() -> void:
	if catchlights.size() < 2 or face_sk == null or eye_l < 0 or eye_r < 0:
		return
	# При моргании веки закрывают глаз — блик гасим, иначе он «висит» поверх века.
	var blinking := blink_time >= 0.0 and blink_time < 0.30
	var show := win_alpha > 0.05 and not blinking
	var sk_xf := face_sk.global_transform
	for i in 2:
		var q := catchlights[i]
		q.visible = show
		if not show:
			continue
		var bone := eye_l if i == 0 else eye_r
		var eye_pos: Vector3 = sk_xf * face_sk.get_bone_global_pose(bone).origin
		# Чуть вперёд к камере и вверх-влево — как отблеск ключевого света.
		q.global_position = eye_pos + Vector3(-0.0022, 0.0036, 0.0155)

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
	torus.rings = 64
	torus.ring_segments = 16
	led_torus = torus
	led_ring.mesh = torus
	led_mat = StandardMaterial3D.new()
	led_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	led_mat.emission_enabled = true
	led_mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	led_mat.emission_energy_multiplier = 2.5
	led_ring.material_override = led_mat
	# Бейдж живёт в ОБОИХ стилях (1.12.121): раньше здесь стоял android_mode —
	# при выключенном андроид-стиле кольцо пряталось до первого settings.
	led_ring.visible = avatar != null
	att.add_child(led_ring)
	# Белая подложка внутри кольца: плоский диск в плоскости кольца, чуть меньше
	# его внутреннего радиуса. Unshaded — ровное белое поле, не зависит от света.
	# Локальная ось Y кольца смотрит от камеры (world −Z), поэтому «вперёд к
	# камере» — это −Y: диск на −0.001, буква на −0.003 (поверх диска).
	led_disc = MeshInstance3D.new()
	var disc := CylinderMesh.new()
	disc.top_radius = 0.0172
	disc.bottom_radius = 0.0172
	disc.height = 0.0006
	disc.radial_segments = 48
	disc.rings = 1
	led_disc.mesh = disc
	var disc_mat := StandardMaterial3D.new()
	disc_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	disc_mat.albedo_color = Color(0.97, 0.97, 0.97, 1.0)
	led_disc.material_override = disc_mat
	led_disc.position = Vector3(0.0, -0.001, 0.0)
	led_disc.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	led_ring.add_child(led_disc)
	# Буква «К» внутри кольца — бейдж как в ярлыке программы (просьба владельца
	# 29.11.2026). Label3D разворачивается к камере сам: читается с любого
	# ракурса, тогда как кольцо остаётся объёмным и держит цвет состояния.
	led_label = Label3D.new()
	led_label.text = BADGE_LETTER
	led_label.font_size = 128
	led_label.pixel_size = 0.00016
	# Цвет проставит _animate_led — тем же, что у кольца. Здесь только стартовый.
	led_label.modulate = Color.WHITE
	led_label.outline_size = 18
	led_label.outline_modulate = BADGE_LETTER_OUTLINE
	led_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	led_label.double_sided = true
	led_label.position = Vector3(0.0, -0.003, 0.0)
	led_ring.add_child(led_label)
	# --- снежинка (личный вид LED-индикатора для нашей Кары) -----------------
	# Белая SVG-текстура (preview/assets/led_snowflake.svg): лучи, кошачьи ушки,
	# тёмный диск. Цвет состояния и пульс даёт modulate в _animate_led — как у
	# кольца. Billboard — снежинка всегда смотрит на камеру.
	led_snow = Sprite3D.new()
	led_snow.texture = load(LED_SNOW_SRC)
	led_snow.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	led_snow.pixel_size = LED_SNOW_PIXEL_SIZE
	led_snow.modulate = Color.WHITE
	led_snow.position = Vector3(0.0, -0.002, 0.0)
	led_snow.visible = false
	led_snow.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	led_ring.add_child(led_snow)
	if on_chest:
		var bone_global: Transform3D = sk.global_transform * sk.get_bone_global_pose(bone_idx)
		var target: Transform3D = Transform3D(Basis(Vector3(1, 0, 0), -PI / 2), bone_global.origin + Vector3(0.07, 0.06, 0.1))
		led_ring.transform = bone_global.affine_inverse() * target
	else:
		led_ring.rotation_degrees = Vector3(-90, 0, 0)
		led_ring.position = Vector3(0.0946, -0.0101, 0.079)
	_apply_led_look()
	_apply_state(bridge_state)

func _apply_led_look() -> void:
	# Личный вид LED-индикатора (снежинка): включён ли. По умолчанию — кольцо.
	if led_ring == null:
		return
	if led_snowflake:
		if led_torus != null:
			led_ring.mesh = null          # торус-кольцо прячем; led_ring — точка крепления
		if led_disc != null:
			led_disc.visible = false      # у снежинки свой тёмный диск, белая подложка не нужна
		if led_label != null:
			led_label.pixel_size = LED_LABEL_PIXEL_SIZE_SNOW
		if led_snow != null:
			led_snow.visible = true
	else:
		if led_torus != null:
			led_ring.mesh = led_torus
		if led_disc != null:
			led_disc.visible = true
		if led_label != null:
			led_label.pixel_size = LED_LABEL_PIXEL_SIZE
		if led_snow != null:
			led_snow.visible = false

func _bridge_url() -> String:
	return "ws://%s:%s" % [bridge_host, bridge_port]

func _bridge_token() -> String:
	# Ядро получает токен из окружения (его выставляет start_kara.ps1),
	# а если переменной нет — генерирует свой и пишет в bridge.token каталога
	# данных (KARA_DATA_DIR, по умолчанию %LOCALAPPDATA%\Kara).
	var token := OS.get_environment("KARA_BRIDGE_TOKEN").strip_edges()
	if not token.is_empty():
		return token
	var candidates: Array[String] = []
	var data_dir := OS.get_environment("KARA_DATA_DIR").strip_edges()
	if not data_dir.is_empty():
		# Ядру можно указать свой каталог данных; файл токена тогда лежит там,
		# а не в %LOCALAPPDATA%\Kara — без этой ветки окно молча не подключалось.
		candidates.append(data_dir.path_join("bridge.token"))
	var base := OS.get_environment("LOCALAPPDATA").strip_edges()
	if not base.is_empty():
		candidates.append(base.path_join("Kara").path_join("bridge.token"))
	if candidates.is_empty():
		push_warning("[bridge] токен: нет ни KARA_DATA_DIR, ни LOCALAPPDATA")
		return token
	for path: String in candidates:
		var f := FileAccess.open(path, FileAccess.READ)
		if f == null:
			continue
		var found := f.get_as_text().trim_prefix(String.chr(0xFEFF)).strip_edges()
		f.close()
		if not found.is_empty():
			return found
		push_warning("[bridge] файл токена пуст: " + path)
	push_warning("[bridge] токен не найден: " + ", ".join(candidates))
	return ""

func _new_bridge_peer() -> WebSocketPeer:
	var peer := WebSocketPeer.new()
	var token := _bridge_token()
	if token.is_empty():
		push_warning("[bridge] X-Kara-Token пуст — ядро отклонит соединение (close 1008)")
	else:
		# Заголовок обязан быть задан до connect_to_url().
		peer.handshake_headers = PackedStringArray(["X-Kara-Token: " + token])
	return peer

func _connect_bridge() -> void:
	ws = _new_bridge_peer()
	conn_wait = 0.0
	ping_wait = HEARTBEAT_S
	last_packet_ms = Time.get_ticks_msec()
	var err := ws.connect_to_url(_bridge_url())
	if err != OK:
		push_warning("[bridge] connect_to_url(%s) вернул код %d" % [_bridge_url(), err])

func _backoff_next() -> float:
	var wait: float = BACKOFF_STEPS[clampi(backoff_i, 0, BACKOFF_STEPS.size() - 1)]
	backoff_i = mini(backoff_i + 1, BACKOFF_STEPS.size() - 1)
	return wait

func _drop_bridge() -> void:
	# Считаем соединение мёртвым: закрываем сокет и пересоздаём peer целиком.
	ws.close()
	if bridge_online:
		bridge_online = false
		print("[bridge] CLOSED (таймаут)")
		_apply_state("idle")
		_on_bridge_lost()
		_update_hint()
	ws = _new_bridge_peer()
	conn_wait = 0.0
	ping_wait = HEARTBEAT_S
	last_packet_ms = Time.get_ticks_msec()
	reconnect_wait = _backoff_next()

func _on_bridge_lost() -> void:
	# Ядро пропало. Всё, что держится ТОЛЬКО его командами, обязано сброситься,
	# иначе окно залипает до перезапуска (находки аудита task-128).
	# 1) Пауза «поверх всех»: её держит ядро, пока открыто меню трея. При мёртвом
	#    ядре меню закрыто, а окно иначе навсегда осталось бы «на паузе» и снова
	#    пряталось за другие окна.
	if topmost_paused:
		topmost_paused = false
		_set_topmost_enabled(true)
		_ensure_on_top(true)
	# 2) Кнопка отправки: без этого она ждала бы ответа от мёртвого ядра до
	#    CHAT_TIMEOUT_MS (180 с) — владелец видел бы «жду подтверждения» впустую.
	if chat_pending:
		_chat_unlock()
		_chat_append("[color=#%s][i]Мост оборвался — ответа не будет[/i][/color]" % _chat_hex("muted"))

func _poll_bridge(delta: float) -> void:
	ws.poll()

	# Пауза перед переподключением: экспоненциальный backoff 1/2/4/8/30 с.
	if reconnect_wait > 0.0:
		reconnect_wait -= delta
		if reconnect_wait <= 0.0:
			reconnect_wait = 0.0
			print("[bridge] retry connect")
			_connect_bridge()
		return

	var rs := ws.get_ready_state()
	if rs == WebSocketPeer.STATE_OPEN:
		backoff_i = 0
		conn_wait = 0.0
		if not bridge_online:
			bridge_online = true
			ping_wait = HEARTBEAT_S
			last_packet_ms = Time.get_ticks_msec()
			print("[bridge] OPEN " + _bridge_url())
			ws.send_text(JSON.stringify({"type": "get_settings"}))
			# Сообщаем состояние окна сразу: после реконнекта ядро и трей
			# должны знать, показана Кара, скрыта или свёрнута.
			_report_visibility(true)
			_update_hint()
		var got_packet := false
		# Ограничиваем разбор за кадр: всплеск пакетов не должен растягивать кадр,
		# остаток очереди спокойно разберём следующим (аудит task-128).
		var budget := BRIDGE_PACKETS_PER_FRAME
		while budget > 0 and ws.get_available_packet_count() > 0:
			budget -= 1
			got_packet = true
			var data := ws.get_packet().get_string_from_utf8()
			# JSON.new().parse() вместо JSON.parse_string(): битый кадр просто
			# игнорируется, без ошибки движка в логе на каждый мусорный пакет.
			var json := JSON.new()
			if json.parse(data) != OK:
				continue
			var msg: Variant = json.data
			# Тип приводим к строке один раз: у мусора type бывает числом или
			# объектом, а сравнение Variant == String в GDScript падает ошибкой
			# исполнения и обрывает разбор остальных пакетов кадра.
			if msg is Dictionary and not ((msg as Dictionary).get("type", "") is String):
				(msg as Dictionary)["type"] = str((msg as Dictionary).get("type", ""))
			if msg is Dictionary and msg.get("type") == "state":
				var dict := msg as Dictionary
				var st := str(dict.get("state", "idle"))
				# append: true — «дополни текущую речь»: при потоковом голосе ядро
				# досылает слова порциями, и перезапускать речь нельзя.
				# Без поля или false — прежний путь: заменить и заякорить заново.
				var append := bool(dict.get("append", false))
				_apply_state(st)
				var raw: Variant = dict.get("words")
				if st == "talking" and raw is Array and (raw as Array).size() > 0:
					_arm_speech(raw as Array, append)
				# «at» — положение в аудио (секунды от начала фразы) на момент
				# отправки сообщения; необязательное поле. Может быть отрицательным:
				# звук ещё не начался, и окно честно ждёт (губы не двигаются).
				# Без поля часы речи ставятся по-прежнему — от прихода сообщения.
				if st == "talking" and dict.has("at"):
					_sync_speech_clock(float(dict.get("at", 0.0)), not append)
			elif msg is Dictionary and msg.get("type") == "command":
				_handle_command(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "settings":
				_apply_settings_msg(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "chat_clipboard_paste_result":
				_chat_paste_result(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "chat_assistant":
				_chat_unlock()
				# Разметка вызова инструмента — служебная: если модель прислала её
				# текстом, в окне её показывать нельзя (живая проверка 04.11.2026).
				var spoken := _chat_strip_markup(str((msg as Dictionary).get("text", "")))
				# Абзацы, списки и заголовки — через конвертер, как в _chat_show:
				# раньше здесь стоял _chat_esc, и ответ Кары выводился сплошным
				# полотном (жалоба владельца 14.11.2026: пустая строка между
				# абзацами не сохранялась, список шёл чёрточками как обычный текст).
				_chat_append("[b][color=#%s]Кара:[/color][/b] " % _chat_hex("assistant") + _chat_bbcode(spoken))
			elif msg is Dictionary and msg.get("type") == "chat_note":
				_chat_append("[color=#%s][i]" % _chat_hex("muted") + _chat_esc(str((msg as Dictionary).get("text", ""))) + "[/i][/color]")
			elif msg is Dictionary and msg.get("type") == "chat_show":
				_chat_show(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "reminder":
				_chat_open(false)
				_chat_append("[b][color=#%s]Напоминание:[/color][/b] " % _chat_hex("title") + _chat_esc(str((msg as Dictionary).get("text", ""))))
			elif msg is Dictionary and msg.get("type") == "chat_user_echo":
				# Сообщение от другого клиента моста (например, агента-разработчика):
				# без этой строки в окне видны ответы Кары, но не вопросы к ней.
				_chat_open(false)
				var who: String = str((msg as Dictionary).get("source", "агент"))
				var label: String = "Агент" if who == "agent" else who.capitalize()
				_chat_append("[b][color=#%s]" % _chat_hex("agent") + _chat_esc(label) + ":[/color][/b] " + _chat_esc(str((msg as Dictionary).get("text", ""))))
				var names = (msg as Dictionary).get("files", [])
				if names is Array and (names as Array).size() > 0:
					_chat_append("[color=#%s][i]Вложения: %s[/i][/color]" % [_chat_hex("muted"), _chat_esc(", ".join(names))])
			elif msg is Dictionary and msg.get("type") == "confirm_request":
				_confirm_show(msg as Dictionary)
			elif msg is Dictionary and msg.get("type") == "pong":
				# Ответ ядра на наш heartbeat: core/bridge.py отвечает на ping, минуя
				# свой обработчик, чтобы соединение не рвалось в простое. Это
				# транспортный ответ, а не сообщение протокола — делать нечего, но и
				# «неизвестным типом» он быть не должен (иначе лог шумит каждые 10 с).
				pass
			elif msg is Dictionary:
				# Сообщение ядра с неизвестным типом раньше пропадало молча, и
				# дрейф протокола было не видно (аудит task-128). Говорим один
				# раз на тип, чтобы не спамить лог на каждом пакете.
				var unknown := str((msg as Dictionary).get("type", ""))
				if not unknown.is_empty() and not bridge_unknown_seen.has(unknown):
					bridge_unknown_seen[unknown] = true
					push_warning("[bridge] неизвестный тип сообщения: " + unknown)
		if got_packet:
			last_packet_ms = Time.get_ticks_msec()
		# Хартбит: раз в 10 с отправляем ping, чтобы ядро подтверждало жизнь.
		ping_wait -= delta
		if ping_wait <= 0.0:
			ping_wait = HEARTBEAT_S
			ws.send_text(JSON.stringify({"type": "ping"}))
		# Пакетов нет дольше 25 с — ядро умерло жёстко, окно не должно
		# оставаться bridge_online=true и ждать ответа 180 с.
		if Time.get_ticks_msec() - last_packet_ms > int(BRIDGE_TIMEOUT_S * 1000.0):
			print("[bridge] нет пакетов > %d с — пересоздаю peer" % int(BRIDGE_TIMEOUT_S))
			_drop_bridge()
	elif rs == WebSocketPeer.STATE_CONNECTING:
		conn_wait += delta
		if conn_wait > 8.0:
			print("[bridge] connect timeout, recreating peer")
			_drop_bridge()
	elif rs == WebSocketPeer.STATE_CLOSED:
		if bridge_online:
			bridge_online = false
			print("[bridge] CLOSED")
			_apply_state("idle")
			_on_bridge_lost()
			_update_hint()
		# В закрытом состоянии тоже пересоздаём peer, а не переиспользуем сокет.
		ws = _new_bridge_peer()
		reconnect_wait = _backoff_next()

func _handle_command(msg: Dictionary) -> void:
	match str(msg.get("command", "")):
		"toggle":
			# Трей (пункт «Скрыть/Показать») и Ctrl+Alt+K шлют именно toggle.
			# Раньше команда работала только при ui_mode == "manual", поэтому у
			# владельца в диалоговом режиме пункт трея был мёртв.
			var shown := _window_shown_now()
			_set_win_visible(not shown)
			if ui_mode == "dialog":
				# После явного показа держим окно: иначе автозатухание по idle
				# спрячет его через несколько секунд.
				pinned = not shown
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
		"mode":
			# Режим окна выбирают в «Настройки…» → «Общие» (жалоба владельца
			# 17.11.2026: клавиша M терялась, и Кара перестала исчезать сама).
			set_ui_mode(str(msg.get("mode", "dialog")))
		"chat_open":
			_chat_toggle()
		"topmost_pause":
			# Ядро заметило открытое меню трея (класс окна #32768): пока оно
			# открыто, «поверх всех» приостановлено — иначе сторож _ensure_on_top
			# поднимает аватар каждые 2 с и меню проваливается под него.
			topmost_paused = true
			_set_topmost_enabled(false)
			_update_hint()
		"topmost_resume":
			topmost_paused = false
			_set_topmost_enabled(true)
			_ensure_on_top(true)
			_update_hint()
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
		# Оформление аватара из «Настройки…» → вкладка «Аватар» (18.12.2026):
		# ядро — одна правда; окно применяет на лету и запоминает у себя.
		var view_changed := false
		if d.has("avatar_brightness"):
			light_scale = clampf(float(d["avatar_brightness"]), 0.25, 1.2)
			_apply_light_scale()
			view_changed = true
		if d.has("avatar_pale"):
			pale_mix = clampf(float(d["avatar_pale"]), 0.0, 1.0)
			_refresh_look()
			view_changed = true
		if d.has("avatar_scale"):
			var ws_new := clampf(float(d["avatar_scale"]), 0.8, 2.5)
			if not is_equal_approx(ws_new, window_scale):
				window_scale = ws_new
				_apply_window_scale()
			view_changed = true
		if d.has("avatar_android"):
			android_mode = bool(d["avatar_android"])
			_refresh_look()
			view_changed = true
		# Личный вид LED-индикатора (25.12.2026): «snowflake» — снежинка,
		# «ring» (дефолт) — прежнее кольцо с «К». Ключ avatar_led в settings.json.
		if d.has("avatar_led"):
			led_snowflake = str(d["avatar_led"]).strip_edges().to_lower() == "snowflake"
			_apply_led_look()
			view_changed = true
		if view_changed:
			_save_settings()
	print("[bridge] settings: chat=%s see=%s clip=%s" % [chat_key, see_hotkey, clip_hotkey])
	_update_hint()

func _apply_state(state: String) -> void:
	bridge_state = state
	if state != "talking":
		speech_active = false
	if STATE_COLORS.has(state):
		state_color = STATE_COLORS[state]
	# Лицо и подсказка обновляются всегда, в том числе в ручном режиме:
	# раньше ранний return при ui_mode != "dialog" замораживал их.
	_pick_emotions()
	_update_hint()
	if ui_mode != "dialog":
		return
	if state == "idle":
		# Затухание только после первого настоящего взаимодействия (см. wake_seen):
		# иначе Кара исчезает сразу после запуска, не успев появиться.
		if wake_seen and win_visible and not pinned and autohide_wait < 0.0:
			autohide_wait = autohide_delay
	else:
		wake_seen = true
		autohide_wait = -1.0
		_set_win_visible(true)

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
	# Буква бейджа — ТОГО ЖЕ цвета, что кольцо (просьба владельца 29.11.2026):
	# бейдж читается как одно целое и повторяет цвет состояния. На снежинке
	# кружок залит цветом индикации (см. SVG + modulate ниже) — там буква белая,
	# чтобы читаться на цветной заливке (просьба владельца 25.12.2026).
	if led_label != null:
		if led_snowflake:
			led_label.modulate = Color(1.0, 1.0, 1.0, c.a)
		else:
			led_label.modulate = c
	# Снежинка (личный вид индикатора) — тот же цвет состояния и тот же пульс:
	# и лучи, и кружок (в текстуре он белый) берут c.
	if led_snow != null:
		led_snow.modulate = c

func _update_hint() -> void:
	if not model_error.is_empty():
		# Ошибка загрузки модели должна быть видна, а не теряться в логе.
		hint.visible = true
		hint.text = "⚠ Не удалось загрузить модель: " + model_error
		return
	hint.visible = hint_shown
	if not hint_shown:
		return
	var mode_name := "ручной" if ui_mode == "manual" else "диалоговый"
	var keys_line := HINT % [chat_key.to_upper(), see_hotkey.to_upper(), clip_hotkey.to_upper()]
	hint.text = "%s%s\nЯркость: %.2f · Бледность: %.2f\nРежим: %s · Состояние: %s" % [title_text, keys_line, light_scale, pale_mix, mode_name, bridge_state]
	if quit_armed_ms > 0 and Time.get_ticks_msec() - quit_armed_ms <= QUIT_CONFIRM_MS:
		hint.text += "\nEsc ещё раз в течение 3 с — выйти"

func _build_chat_window() -> void:
	if chat_win != null:
		return
	get_tree().root.gui_embed_subwindows = false
	chat_win = Window.new()
	chat_win.title = "Кара — диалог"
	chat_size_guard = true
	chat_win.size = chat_size
	chat_size_guard = false
	chat_win.min_size = Vector2i(360, 420)
	# Владелец потянул за рамку — запомнить размер (при следующем открытии тот же).
	chat_win.size_changed.connect(_chat_size_changed)
	# Диалог должен быть поверх остальных окон всё время своей жизни. Кроме
	# паузы «поверх всех»: она держится, пока открыто меню трея, — иначе чат
	# перекроет это меню (см. topmost_paused и _set_topmost_enabled).
	chat_win.always_on_top = not topmost_paused
	chat_win.visible = false
	chat_win.files_dropped.connect(_chat_files_dropped)
	# Файлы принимаем и в ГЛАВНОМ окне: если курсор над аватаром, событие
	# приходит главному окну, а не окну чата — раньше такое перетаскивание
	# просто терялось.
	var root_window := get_window()
	if root_window != null and root_window != chat_win:
		root_window.files_dropped.connect(_chat_files_dropped)
	chat_win.window_input.connect(_chat_window_input)
	chat_win.close_requested.connect(_chat_hide)
	var panel := PanelContainer.new()
	panel.set_anchors_preset(Control.PRESET_FULL_RECT)
	var panel_sb := StyleBoxFlat.new()
	panel_sb.bg_color = _chat_color("panel_bg")
	panel_sb.set_content_margin_all(10.0)
	panel.add_theme_stylebox_override("panel", panel_sb)
	chat_panel_sb = panel_sb
	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 8)
	panel.add_child(vbox)
	chat_log = RichTextLabel.new()
	chat_log.bbcode_enabled = true
	chat_log.scroll_following = true
	chat_log.selection_enabled = true
	# Перенос по словам, без обрезки правого края: длинная строка должна
	# переноситься, а не уходить за границу окна (жалоба владельца 14.11.2026).
	chat_log.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	# Ссылки видно как ссылки: подчёркивание, а курсор-руку над meta даёт движок.
	chat_log.meta_underlined = true
	chat_log.meta_clicked.connect(_chat_meta_clicked)
	chat_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	chat_log.add_theme_font_size_override("normal_font_size", chat_font_size)
	chat_log.add_theme_font_size_override("bold_font_size", chat_font_size)
	chat_log.add_theme_font_size_override("italics_font_size", chat_font_size)
	chat_log.add_theme_color_override("default_color", Color(0.87, 0.89, 0.93))
	# Мышь ловим явно (выделение в ЛЮБУЮ сторону), плюс своё контекстное меню:
	# у RichTextLabel готового меню нет, а владелец просит «Копировать»/«Выделить всё».
	chat_log.mouse_filter = Control.MOUSE_FILTER_STOP
	# Пока тянем выделение, автопрокрутка выключена: иначе она перебивает
	# выделение сверху вниз и «тянуть» можно было только снизу вверх.
	chat_log.gui_input.connect(_chat_log_gui)
	chat_menu = PopupMenu.new()
	chat_menu.add_item("Копировать", 1)
	chat_menu.add_item("Выделить всё", 2)
	chat_menu.add_separator()
	chat_menu.add_item("Очистить окно", 3)
	chat_menu.id_pressed.connect(_chat_menu_pick)
	chat_win.add_child(chat_menu)
	vbox.add_child(chat_log)
	# --- строка статуса: пульсирующая точка + таймер ожидания ответа ----------
	chat_status_row = HBoxContainer.new()
	chat_status_row.add_theme_constant_override("separation", 8)
	chat_status_row.visible = false
	chat_status_dot = ChatPulseDot.new()
	chat_status_dot.custom_minimum_size = Vector2(18, 18)
	chat_status_dot.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	chat_status_row.add_child(chat_status_dot)
	chat_status_label = Label.new()
	chat_status_label.text = "Кара думает…"
	chat_status_label.add_theme_font_size_override("font_size", maxi(11, chat_font_size - 2))
	chat_status_row.add_child(chat_status_label)
	vbox.add_child(chat_status_row)
	# Строка вложений — ПОДПИСЬ, а не кнопка. Раньше клик по ней молча стирал
	# список (подпись «нажми, чтобы убрать» читалась как «посмотреть файл»), и
	# вложение выглядело «не дошедшим». Убирает отдельная кнопка.
	var attach_row := HBoxContainer.new()
	attach_row.add_theme_constant_override("separation", 6)
	chat_attach = Label.new()
	chat_attach.visible = false
	chat_attach.clip_text = true
	chat_attach.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	chat_attach.add_theme_font_size_override("font_size", chat_font_size - 2)
	attach_row.add_child(chat_attach)
	chat_attach_clear = Button.new()
	chat_attach_clear.text = "Убрать"
	chat_attach_clear.visible = false
	chat_attach_clear.flat = true
	chat_attach_clear.add_theme_font_size_override("font_size", chat_font_size - 3)
	chat_attach_clear.pressed.connect(_chat_clear_files)
	attach_row.add_child(chat_attach_clear)
	vbox.add_child(attach_row)

	chat_input = TextEdit.new()
	chat_input.placeholder_text = "Напиши Каре… Enter — отправить, Shift+Enter — новая строка"
	chat_input.custom_minimum_size = Vector2(0, 64)
	chat_input.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	chat_input.scroll_fit_content_height = true
	chat_input.add_theme_font_size_override("font_size", chat_font_size)
	var input_sb := StyleBoxFlat.new()
	input_sb.bg_color = _chat_color("input_bg")
	input_sb.set_content_margin_all(8.0)
	input_sb.set_corner_radius_all(6)
	chat_input.add_theme_stylebox_override("normal", input_sb)
	chat_input.add_theme_stylebox_override("focus", input_sb)
	chat_input_sb = input_sb
	chat_input.gui_input.connect(_chat_input_gui)
	# «A−»/«A+» — рядом с полем ввода: компактно, без отдельной панели-рамки и
	# без изменения высоты строки (поле ввода как было 64 px, так и осталось).
	chat_input.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var input_row := HBoxContainer.new()
	input_row.add_theme_constant_override("separation", 6)
	input_row.add_child(chat_input)
	var font_row := HBoxContainer.new()
	font_row.add_theme_constant_override("separation", 2)
	# «Тема» — светлая/тёмная, выбор хранится в settings.cfg (просьба владельца
	# 15.11.2026). Ставим перед A−/A+: рядом похожие служебные кнопки.
	chat_theme_btn = Button.new()
	chat_theme_btn.text = "Тема"
	chat_theme_btn.flat = true
	chat_theme_btn.add_theme_font_size_override("font_size", 13)
	chat_theme_btn.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	chat_theme_btn.pressed.connect(_chat_theme_toggle)
	font_row.add_child(chat_theme_btn)
	chat_font_minus = Button.new()
	chat_font_minus.text = "A−"
	chat_font_minus.flat = true
	chat_font_minus.tooltip_text = "Меньше шрифт чата (Ctrl+-)"
	chat_font_minus.add_theme_font_size_override("font_size", 13)
	chat_font_minus.custom_minimum_size = Vector2(30, 0)
	chat_font_minus.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	chat_font_minus.pressed.connect(func() -> void: _chat_font_nudge(-CHAT_FONT_STEP))
	font_row.add_child(chat_font_minus)
	chat_font_plus = Button.new()
	chat_font_plus.text = "A+"
	chat_font_plus.flat = true
	chat_font_plus.tooltip_text = "Больше шрифт чата (Ctrl+=)"
	chat_font_plus.add_theme_font_size_override("font_size", 13)
	chat_font_plus.custom_minimum_size = Vector2(30, 0)
	chat_font_plus.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	chat_font_plus.pressed.connect(func() -> void: _chat_font_nudge(CHAT_FONT_STEP))
	font_row.add_child(chat_font_plus)
	input_row.add_child(font_row)
	vbox.add_child(input_row)
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 8)
	chat_voice = CheckButton.new()
	chat_voice.text = "Голос"
	chat_voice.button_pressed = true
	chat_voice.tooltip_text = "Произносить ответы чата вслух"
	chat_voice.add_theme_font_size_override("font_size", 13)
	row.add_child(chat_voice)
	# «Очистить» и «Добавить файл» — в том же акцентном оформлении, что и
	# «Отправить» (просьба владельца 20.12.2026): см. _chat_style_accent_buttons.
	chat_clear_btn = Button.new()
	chat_clear_btn.text = "Очистить"
	chat_clear_btn.add_theme_font_size_override("font_size", 13)
	chat_clear_btn.pressed.connect(_chat_clear)
	row.add_child(chat_clear_btn)
	# «Добавить файл»: раньше файлы можно было только перетащить в окно, и о такой
	# возможности никто не догадывался. Кнопка открывает системный диалог Windows.
	chat_file_btn = Button.new()
	chat_file_btn.text = "Добавить файл"
	chat_file_btn.tooltip_text = "Показать Каре документ, картинку или текст (до %d файлов)" % CHAT_MAX_FILES
	chat_file_btn.add_theme_font_size_override("font_size", 13)
	chat_file_btn.pressed.connect(_chat_pick_files)
	row.add_child(chat_file_btn)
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
	# Размеры и доступность кнопок размера — из сохранённого значения.
	_apply_chat_font()
	# Тема из настроек перекрашивает панель, ввод и подписи сразу при сборке.
	_apply_chat_theme()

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
			_chat_append("[color=#%s][i]Максимум файлов — %d[/i][/color]" % [_chat_hex("muted"), CHAT_MAX_FILES])
			return
		chat_files.append(p)
		_chat_refresh_attach()
		_chat_append("[color=#%s][i]Вставлено изображение: %s[/i][/color]" % [_chat_hex("muted"), _chat_esc(String(p).get_file())])
	elif kind == "text":
		if chat_input == null:
			return
		var t := str(msg.get("text", ""))
		if not t.is_empty():
			chat_input.insert_text_at_caret(t)

func _request_emergency_stop() -> void:
	# Аварийный стоп: говорим ядру прекратить выполнение немедленно.
	if ws != null and ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
		ws.send_text(JSON.stringify({"type": "emergency_stop"}))
	_chat_open(false)
	_chat_append("[b][color=#%s]Стоп![/color][/b] просила прекратить выполнение" % _chat_hex("stop"))


func _chat_open(grab_focus: bool) -> void:
	if chat_win == null:
		_build_chat_window()
	# Окно чата — ДОЧЕРНЕЕ окно аватара, поэтому со свёрнутым аватаром оно не
	# показывается вовсе (та же болезнь, что у окна вопроса: жалоба владельца
	# 03.12.2026 «окно не поднимается»). Будим главное окно перед показом.
	_confirm_wake_main()
	# Поднимаем поверх остальных окон и при повторном показе — но не во время
	# паузы «поверх всех» (она держится, пока открыто меню трея).
	chat_win.always_on_top = not topmost_paused
	if not chat_win.visible:
		chat_win.show()
		_place_chat_window()
	if grab_focus:
		chat_input.grab_focus()

func _place_chat_window() -> void:
	# Окно диалога должно помещаться на экране ЦЕЛИКОМ и не липнуть к кромке:
	# с запасом по краям и с подгонкой размера, если экран меньше окна
	# (жалоба владельца 14.11.2026). Позицию, выбранную человеком, не сбрасываем
	# на каждом показе — только подтягиваем внутрь видимой области.
	if chat_win == null:
		return
	var margin := 32
	var screen := DisplayServer.window_get_current_screen()
	var bounds := Rect2i(Vector2i.ZERO, DisplayServer.window_get_size())
	if screen >= 0 and screen < DisplayServer.get_screen_count():
		bounds = DisplayServer.screen_get_usable_rect(screen)
	if bounds.size.x > 2 * margin and bounds.size.y > 2 * margin:
		var fit := Vector2i(
			mini(chat_win.size.x, bounds.size.x - 2 * margin),
			mini(chat_win.size.y, bounds.size.y - 2 * margin)
		)
		if fit != chat_win.size:
			# Подгонка под маленький экран — не выбор владельца: не сохраняем.
			chat_size_guard = true
			chat_win.size = fit
			chat_size_guard = false
		var pos := chat_win.position
		if not chat_placed:
			chat_placed = true
			pos = Vector2i(
				bounds.end.x - chat_win.size.x - margin,
				bounds.position.y + margin + 16
			)
		var max_x := maxi(bounds.position.x + margin, bounds.end.x - chat_win.size.x - margin)
		var max_y := maxi(bounds.position.y + margin, bounds.end.y - chat_win.size.y - margin)
		chat_win.position = Vector2i(
			clampi(pos.x, bounds.position.x + margin, max_x),
			clampi(pos.y, bounds.position.y + margin, max_y)
		)

func _chat_hide() -> void:
	if chat_win != null:
		chat_win.hide()
	# Окно закрыли раньше, чем истекла задержка, — размер всё равно не теряем.
	if chat_size_save_at > 0:
		chat_size_save_at = 0
		_save_settings()

func _chat_size_changed() -> void:
	# Владелец изменил размер окна диалога — запоминаем (отложенно, см. _process).
	# Свои изменения (сборка окна, подгонка под экран) закрыты chat_size_guard.
	if chat_win == null or chat_size_guard or not chat_win.visible:
		return
	var sz := chat_win.size
	if sz.x < 1 or sz.y < 1:
		return
	var next := Vector2i(maxi(sz.x, 360), maxi(sz.y, 420))
	if next == chat_size:
		return
	chat_size = next
	chat_size_save_at = Time.get_ticks_msec() + 400

func _chat_size_save_tick() -> void:
	# Записать размер после того, как владелец закончил тянуть рамку.
	if chat_size_save_at > 0 and Time.get_ticks_msec() >= chat_size_save_at:
		chat_size_save_at = 0
		_save_settings()

func _chat_window_input(event: InputEvent) -> void:
	if event is InputEventKey and (event as InputEventKey).pressed and not (event as InputEventKey).echo:
		var key_event := event as InputEventKey
		if key_event.keycode == KEY_ESCAPE:
			# Выделение снимаем перед закрытием: иначе следующий показ начинается
			# с «залипшим» выделением.
			if chat_log != null:
				chat_log.deselect()
			_chat_hide()
		# Ctrl+= / Ctrl+- — размер шрифта чата. Ctrl+V не трогаем: вставку
		# обрабатывает _chat_input_gui.
		elif key_event.ctrl_pressed and key_event.keycode == KEY_EQUAL:
			_chat_font_nudge(CHAT_FONT_STEP)
		elif key_event.ctrl_pressed and key_event.keycode == KEY_MINUS:
			_chat_font_nudge(-CHAT_FONT_STEP)
		# Ctrl+C / Ctrl+A — работа с текстом ОТВЕТА. Пока курсор в поле ввода
		# вопроса, не перехватываем: там свои Ctrl+C/Ctrl+A.
		elif key_event.ctrl_pressed and key_event.keycode == KEY_C and not _chat_input_focused():
			_chat_copy_selection()
			get_viewport().set_input_as_handled()
		elif key_event.ctrl_pressed and key_event.keycode == KEY_A and not _chat_input_focused():
			if chat_log != null:
				chat_log.select_all()
			get_viewport().set_input_as_handled()
		elif not key_event.ctrl_pressed and not _chat_input_focused():
			# Оформление аватара и при открытом чате: раньше G/-/=/[/] жили только
			# в _unhandled_input окна аватара и «не работали», пока фокус в чате.
			# Поле ввода не трогаем: когда курсор в нём, эти клавиши печатают текст.
			_handle_view_hotkey(key_event)

func _chat_input_focused() -> bool:
	return chat_input != null and chat_input.has_focus()

func _chat_log_gui(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_RIGHT and mb.pressed:
			# Правая кнопка в области лога → контекстное меню рядом с курсором.
			if chat_menu != null:
				# Меню — отдельное окно: его position задаётся в ЭКРАННЫХ
				# координатах. Складываем: место клика в логе + положение лога в
				# окне чата + положение самого окна на экране. Раньше последнюю
				# часть забывали, и меню уезжало в другой конец монитора
				# (жалоба владельца 14.11.2026).
				var at: Vector2i = Vector2i(chat_log.global_position + mb.position)
				if chat_win != null and not chat_win.gui_embed_subwindows:
					at += chat_win.position
				chat_menu.position = at
				chat_menu.popup()
			chat_log.accept_event()
			return
		if mb.button_index == MOUSE_BUTTON_LEFT and chat_log != null:
			# Тянем выделение: автопрокрутка на время тяги выключена, иначе она
			# перебивает выделение и «тянуть» получалось только снизу вверх.
			# После отпускания она возвращается, если ничего не выделено.
			if mb.pressed:
				chat_log.scroll_following = false
			else:
				chat_log.scroll_following = not _chat_has_selection()

func _chat_has_selection() -> bool:
	return chat_log != null and not chat_log.get_selected_text().is_empty()

func _chat_menu_pick(id: int) -> void:
	match id:
		1:
			_chat_copy_selection()
		2:
			if chat_log != null:
				chat_log.select_all()
		3:
			_chat_clear()

func _chat_copy_selection() -> void:
	if chat_log == null:
		return
	var selected := chat_log.get_selected_text()
	if selected.is_empty():
		# Ничего не выделено — копируем весь ответ: владелец хочет «скопировать
		# ответ» одной командой, а не выделять мышью с точностью до символа.
		selected = chat_log.get_parsed_text()
	DisplayServer.clipboard_set(selected)

func _chat_font_nudge(delta: int) -> void:
	# На границах диапазона значение просто не меняется — без ошибок и записей.
	var target := clampi(chat_font_size + delta, CHAT_FONT_MIN, CHAT_FONT_MAX)
	if target == chat_font_size:
		return
	chat_font_size = target
	_apply_chat_font()
	_save_settings()

func _chat_font_variation(path: String, weight: int) -> Font:
	# Вариативный TTF (Unbounded/Manrope — ось wght) → FontVariation с нужным
	# весом. Файла нет (или не импортирован) — null: остаётся штатный шрифт.
	if not ResourceLoader.exists(path):
		return null
	var base := load(path) as Font
	if base == null:
		return null
	var fv := FontVariation.new()
	fv.base_font = base
	var ts := TextServerManager.get_primary_interface()
	var tag := 0x77676874  # 'wght'
	if ts != null:
		var got := ts.name_to_tag("wght")
		if got != 0:
			tag = got
	fv.variation_opentype = {tag: weight}
	return fv

func _ensure_chat_fonts() -> void:
	if chat_fonts_ready:
		return
	chat_fonts_ready = true
	# Manrope — текст (450 — чуть плотнее regular), Unbounded — имена и заголовки.
	chat_font_text = _chat_font_variation(CHAT_FONT_TEXT_PATH, 450)
	chat_font_display = _chat_font_variation(CHAT_FONT_DISPLAY_PATH, 650)

func _apply_chat_font() -> void:
	chat_font_size = clampi(chat_font_size, CHAT_FONT_MIN, CHAT_FONT_MAX)
	var size := chat_font_size
	if chat_input != null:
		chat_input.add_theme_font_size_override("font_size", size)
	if chat_log != null:
		chat_log.add_theme_font_size_override("normal_font_size", size)
		chat_log.add_theme_font_size_override("bold_font_size", size)
		chat_log.add_theme_font_size_override("italics_font_size", size)
	# Подписи вложений следуют за размером чата с прежним смещением: при дефолте
	# выходит ровно 13 и 12, то есть вид окна не меняется.
	if chat_attach != null:
		chat_attach.add_theme_font_size_override("font_size", maxi(10, size - 2))
	if chat_attach_clear != null:
		chat_attach_clear.add_theme_font_size_override("font_size", maxi(10, size - 3))
	if chat_font_minus != null:
		chat_font_minus.disabled = size <= CHAT_FONT_MIN
	if chat_font_plus != null:
		chat_font_plus.disabled = size >= CHAT_FONT_MAX
	# Шрифты окна: Manrope — текст и подписи, Unbounded — жирный (имена «Ты:»/
	# «Кара:», заголовки). Файлов нет — остаётся штатный шрифт Godot.
	_ensure_chat_fonts()
	if chat_font_text != null:
		if chat_input != null:
			chat_input.add_theme_font_override("font", chat_font_text)
		if chat_log != null:
			chat_log.add_theme_font_override("normal_font", chat_font_text)
		if chat_status_label != null:
			chat_status_label.add_theme_font_override("font", chat_font_text)
		if chat_win != null:
			for node in chat_win.find_children("*", "Button", true, false):
				(node as Control).add_theme_font_override("font", chat_font_text)
			for node in chat_win.find_children("*", "Label", true, false):
				(node as Control).add_theme_font_override("font", chat_font_text)
	if chat_font_display != null and chat_log != null:
		chat_log.add_theme_font_override("bold_font", chat_font_display)
	if chat_status_label != null:
		chat_status_label.add_theme_font_size_override("font_size", maxi(11, size - 2))

# --- тема окна диалога (светлая/тёмная) --------------------------------------

func _chat_theme() -> Dictionary:
	# Неизвестное значение из settings.cfg — тихо возвращаемся к тёмной.
	if not CHAT_THEMES.has(chat_theme):
		chat_theme = "dark"
	return CHAT_THEMES[chat_theme]

func _chat_color(key: String) -> Color:
	return _chat_theme()[key]

func _chat_hex(key: String) -> String:
	return str(_chat_theme()[key])

func _chat_theme_toggle() -> void:
	chat_theme = "light" if chat_theme != "light" else "dark"
	_apply_chat_theme()
	_save_settings()

func _build_light_theme() -> Theme:
	# Отдельный ресурс Theme: в светлом режиме кнопки, подписи и поле ввода
	# обязаны быть тёмными (дефолтная тема Godot — светло-серый текст на тёмном,
	# на белом фоне он пропадает). Тёмный режим темы не трогает: там вид как
	# до появления тем.
	var t := Theme.new()
	var ctrl := _chat_color("control")
	var text := _chat_color("text")
	for state in [
		"font_color", "font_hover_color", "font_pressed_color",
		"font_focus_color", "font_hover_pressed_color",
	]:
		t.set_color(state, "Button", ctrl)
	t.set_color("font_disabled_color", "Button", Color(ctrl, 0.45))
	for state in ["font_color", "font_hover_color", "font_pressed_color", "font_hover_pressed_color"]:
		t.set_color(state, "CheckButton", ctrl)
	t.set_color("font_disabled_color", "CheckButton", Color(ctrl, 0.45))
	t.set_color("font_color", "Label", ctrl)
	t.set_color("font_color", "TextEdit", text)
	t.set_color("font_placeholder_color", "TextEdit", Color(text, 0.45))
	t.set_color("caret_color", "TextEdit", text)
	t.set_color("default_color", "RichTextLabel", text)
	return t

func _chat_style_accent_button(btn: Button) -> void:
	# Акцентная кнопка в стиле «Отправить»: заливка цветом accent (в светлой
	# теме он темнее — текст остаётся белым), скругление 9, отступы.
	if btn == null:
		return
	var accent := Color.from_string(_chat_hex("accent"), Color(0.48, 0.57, 0.9))
	var sb := StyleBoxFlat.new()
	sb.bg_color = accent
	sb.set_corner_radius_all(9)
	sb.content_margin_left = 14.0
	sb.content_margin_right = 14.0
	sb.content_margin_top = 6.0
	sb.content_margin_bottom = 6.0
	btn.add_theme_stylebox_override("normal", sb)
	var hover := sb.duplicate() as StyleBoxFlat
	hover.bg_color = accent.lightened(0.12)
	btn.add_theme_stylebox_override("hover", hover)
	var pr := sb.duplicate() as StyleBoxFlat
	pr.bg_color = accent.darkened(0.12)
	btn.add_theme_stylebox_override("pressed", pr)
	var dis := sb.duplicate() as StyleBoxFlat
	dis.bg_color = Color(accent, 0.35)
	btn.add_theme_stylebox_override("disabled", dis)
	for st in ["font_color", "font_hover_color", "font_pressed_color", "font_focus_color"]:
		btn.add_theme_color_override(st, Color(1, 1, 1))
	btn.add_theme_color_override("font_disabled_color", Color(1, 1, 1, 0.6))

func _chat_style_accent_buttons() -> void:
	# «Отправить», «Очистить», «Добавить файл» — одно оформление (владелец 20.12.2026).
	_chat_style_accent_button(chat_send_btn)
	_chat_style_accent_button(chat_clear_btn)
	_chat_style_accent_button(chat_file_btn)

func _apply_chat_theme() -> void:
	var t := _chat_theme()
	if chat_panel_sb != null:
		chat_panel_sb.bg_color = t["panel_bg"]
	if chat_input_sb != null:
		chat_input_sb.bg_color = t["input_bg"]
		chat_input_sb.set_border_width_all(1)
		chat_input_sb.border_color = Color(t["text"], 0.14)
	if chat_log != null:
		chat_log.add_theme_color_override("default_color", t["text"])
	if chat_input != null:
		chat_input.add_theme_color_override("font_color", t["text"])
		chat_input.add_theme_color_override("font_placeholder_color", Color(t["text"], 0.45))
		chat_input.add_theme_color_override("caret_color", t["text"])
	if chat_win != null:
		if chat_theme == "light":
			if chat_light_theme == null:
				chat_light_theme = _build_light_theme()
			chat_win.theme = chat_light_theme
		else:
			chat_win.theme = null
	if chat_theme_btn != null:
		chat_theme_btn.tooltip_text = "Сменить тему окна — сейчас %s" % (
			"тёмная" if chat_theme == "dark" else "светлая"
		)
	_chat_style_accent_buttons()
	if chat_status_label != null:
		chat_status_label.add_theme_color_override(
			"font_color", Color.from_string(_chat_hex("muted"), Color(1, 1, 1))
		)
	if chat_status_dot != null:
		chat_status_dot.color = Color.from_string(_chat_hex("accent"), Color(1, 1, 1))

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
		_chat_append("[color=#%s][i]Мост с ядром не подключён.[/i][/color]" % _chat_hex("error"))
		return
	var text := chat_input.text.strip_edges()
	var files := chat_files.duplicate()
	if text.is_empty() and files.is_empty():
		return
	_chat_append("[b][color=#%s]Ты:[/color][/b] " % _chat_hex("accent") + _chat_esc(text))
	if files.size() > 0:
		var names: Array[String] = []
		for p in files:
			names.append(String(p).get_file())
		# Явно показываем, что приложено и ЖДЁМ подтверждения от ядра: раньше
		# понять, ушло вложение или нет, можно было только опытным путём.
		_chat_append("[color=#%s][i]Приложено: %s — жду подтверждения от Кары[/i][/color]" % [_chat_hex("muted"), _chat_esc(", ".join(names))])
	chat_input.text = ""
	chat_files = PackedStringArray()
	_chat_refresh_attach()
	chat_pending = true
	chat_send_btn.disabled = true
	chat_unlock_at = Time.get_ticks_msec() + CHAT_TIMEOUT_MS
	chat_status_since = Time.get_ticks_msec()
	_chat_status_tick()
	var payload := {
		"type": "chat_user",
		"text": text,
		# Пути передаём КАК ЕСТЬ, строкой: искажать или «озвучивать» их нельзя —
		# иначе ядро ищет файл по ослышке (живой случай: «Ф18 ПРОТИВОВИРУСНЫЕ
		# СРЕДСТВА.docx» дошло как «ГВ-экно»).
		"files": Array(files),
		"voice": chat_voice.button_pressed,
	}
	if chat_send_callable.is_valid():
		chat_send_callable.call(payload)
	else:
		ws.send_text(JSON.stringify(payload))

func _chat_unlock() -> void:
	chat_pending = false
	chat_unlock_at = 0
	if chat_send_btn != null:
		chat_send_btn.disabled = false
	_chat_status_hide()

func _chat_files_dropped(files: PackedStringArray) -> void:
	for f in files:
		if chat_files.size() >= CHAT_MAX_FILES:
			break
		if not chat_files.has(f):
			chat_files.append(f)
	_chat_refresh_attach()




func _build_confirm_panel(parent: Control) -> void:
	# Вопрос показываем ПОВЕРХ АВАТАРА: аватар всегда «поверх всех», и его видно
	# (прозрачность на время вопроса снимается). Отдельное окно Windows в живой
	# сессии владельца вперёд не выходило — владелец слышал только звук.
	#
	# Раскладка РУЧНАЯ и на простых элементах: контейнеры в свободном слое тянут
	# размеры из содержимого, и панель раздувалась до 8416 px (живой замер
	# 03.12.2026: текст растягивался, кнопки уезжали в самый верх).
	confirm_layer = CanvasLayer.new()
	confirm_layer.layer = 128
	add_child(confirm_layer)

	confirm_panel = Panel.new()
	confirm_panel.visible = false
	# Фон задаём ЯВНО и непрозрачным: окно аватара прозрачное (per-pixel
	# transparency), и панель со стилем из темы просвечивала — владелец видел
	# только текст, висящий над рабочим столом (жалоба 03.12.2026).
	var style := StyleBoxFlat.new()
	style.bg_color = Color(0.11, 0.11, 0.14, 1.0)
	style.border_color = Color(0.52, 0.40, 0.85, 1.0)
	style.set_border_width_all(2)
	style.set_corner_radius_all(10)
	confirm_panel.add_theme_stylebox_override("panel", style)
	confirm_layer.add_child(confirm_panel)

	confirm_label = Label.new()
	confirm_label.autowrap_mode = TextServer.AUTOWRAP_OFF
	confirm_label.add_theme_font_size_override("font_size", 15)
	#: Светлый текст на тёмной панели: иначе на светлых обоях не читается.
	confirm_label.add_theme_color_override("font_color", Color(0.96, 0.96, 0.98))
	confirm_label.vertical_alignment = VERTICAL_ALIGNMENT_TOP
	confirm_panel.add_child(confirm_label)

	confirm_ok_btn = Button.new()
	confirm_ok_btn.text = "Разрешить"
	confirm_ok_btn.pressed.connect(func() -> void: _confirm_answer(true))
	confirm_panel.add_child(confirm_ok_btn)

	confirm_no_btn = Button.new()
	confirm_no_btn.text = "Отмена"
	confirm_no_btn.pressed.connect(func() -> void: _confirm_answer(false))
	confirm_panel.add_child(confirm_no_btn)








func _confirm_escape_pressed(event: InputEvent) -> bool:
	# Esc обязан отменять вопрос — безопасное действие. Раньше за это отвечал класс
	# ConfirmEsc, который нигде не подключался (мёртвый код, аудит 05.12.2026),
	# и клавиша не работала: помогала только кнопка «Отмена».
	if confirm_panel == null or not confirm_panel.visible:
		return false
	if event is InputEventKey and event.pressed and not event.echo \
			and event.keycode == KEY_ESCAPE:
		_confirm_answer(false)
		return true
	return false


func _confirm_wake_main() -> void:
	# Вопрос нельзя показывать на свёрнутом окне: окно вопроса — ДОЧЕРНЕЕ окно
	# аватара, и Windows убирает его вместе с родителем. Живой случай 03.12.2026:
	# ядро спросило подтверждение, а через 7 секунд автозапуск свернул аватар —
	# владелец вопроса не видел, и через 60 с пришёл отказ по таймауту.
	if DisplayServer.window_get_mode() == DisplayServer.WINDOW_MODE_MINIMIZED:
		DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_WINDOWED)
		win_visible = true
		win_alpha = 1.0
		_apply_window_alpha()
		_restore_os_window()
	if DisplayServer.has_method("window_move_to_foreground"):
		DisplayServer.window_move_to_foreground()


func _confirm_note(message: String) -> void:
	# Запись о том, что произошло с окном вопроса: по ней видно, доходит ли
	# сообщение до окна и удаётся ли его показать (живой случай 03.12.2026 —
	# владелец слышал звук, но окна не видел, а следов не оставалось).
	if confirm_log_path.is_empty():
		confirm_log_path = OS.get_user_data_dir().path_join("kara_confirm.log")
	var line := "%s  %s\n" % [Time.get_datetime_string_from_system(), message]
	var file := FileAccess.open(confirm_log_path, FileAccess.READ_WRITE)
	if file == null:
		file = FileAccess.open(confirm_log_path, FileAccess.WRITE)
	if file == null:
		return
	file.seek_end()
	file.store_string(line)
	file.close()


func _confirm_show_over_avatar() -> void:
	# Вопрос поверх аватара: главное окно всегда «поверх всех» и его видно
	# (прозрачность снимается в _confirm_show), поэтому владелец гарантированно
	# увидит кнопки, даже если отдельное окно почему-то не вышло вперёд.
	if confirm_panel == null:
		return
	if confirm_layer == null:
		confirm_layer = CanvasLayer.new()
		confirm_layer.layer = 128
		add_child(confirm_layer)
	confirm_panel.reparent(confirm_layer)
	confirm_panel.visible = true
	var view := get_viewport().get_visible_rect()
	var width: float = minf(view.size.x - 40.0, 520.0)
	# Высоту считаем ПО ТЕКСТУ, а не наугад: длинный путь в вопросе переносится,
	# и панель обязана вместить его целиком.
	var font := confirm_label.get_theme_font("font")
	var font_size := confirm_label.get_theme_font_size("font_size")
	var inner: float = maxf(width - 2.0 * CONFIRM_MARGIN, 160.0)
	var text_size := font.get_multiline_string_size(
		confirm_label.text, HORIZONTAL_ALIGNMENT_LEFT, inner, font_size
	)
	var height: float = maxf(
		float(int(ceil(text_size.y))) + 2.0 * CONFIRM_MARGIN + 10.0 + CONFIRM_BUTTON_H + 8.0,
		140.0
	)
	height = minf(height, view.size.y - 40.0)
	confirm_panel.position = Vector2((view.size.x - width) / 2.0, (view.size.y - height) / 2.0)
	confirm_panel.size = Vector2(width, height)
	# Внутри — ручное расположение: контейнеры в свободном слое дают рыхлую
	# раскладку, а нам нужны ровные отступы и кнопки под текстом.
	confirm_label.position = Vector2(CONFIRM_MARGIN, CONFIRM_MARGIN)
	confirm_label.size = Vector2(inner, height - 2.0 * CONFIRM_MARGIN - CONFIRM_BUTTON_H - 10.0)
	var row_y: float = height - CONFIRM_MARGIN - CONFIRM_BUTTON_H
	if confirm_ok_btn != null and confirm_no_btn != null:
		confirm_no_btn.position = Vector2(width - CONFIRM_MARGIN - 130.0, row_y)
		confirm_ok_btn.position = Vector2(width - CONFIRM_MARGIN - 130.0 * 2.0 - 10.0, row_y)
		confirm_ok_btn.size = Vector2(130.0, CONFIRM_BUTTON_H)
		confirm_no_btn.size = Vector2(130.0, CONFIRM_BUTTON_H)
	_confirm_note("вопрос показан поверх аватара: панель %s размер %s" % [
		confirm_panel.position, confirm_panel.size])






func _wrap_question(text: String, limit: int = 58) -> String:
	# Свой перенос по словам: предсказуемо по высоте и без капризов авто-переноса.
	var lines: PackedStringArray = []
	var line := ""
	for word in text.split(" ", false):
		if line.is_empty():
			line = word
		elif line.length() + 1 + word.length() <= limit:
			line += " " + word
		else:
			lines.append(line)
			line = word
	if not line.is_empty():
		lines.append(line)
	return "\n".join(lines)


func _confirm_show(msg: Dictionary) -> void:
	var token := str(msg.get("id", ""))
	if token.is_empty() or confirm_panel == null:
		return
	confirm_id = token
	confirm_label.text = _wrap_question(str(msg.get("text", "Разрешить действие?")))
	# Аватар оставляем на виду (автоскрытие и «мышь насквозь» выключаем): вопрос
	# должен быть виден и кликабелен в любом состоянии окна.
	# Прежнюю «пришпиленность» запоминаем ТОЛЬКО у первого вопроса: иначе второй
	# запрос подряд записал бы в сохранённое уже взведённое значение и окно
	# осталось бы пришпиленным навсегда.
	if not confirm_hold:
		confirm_saved_pinned = pinned
	confirm_hold = true
	confirm_arm_left = CONFIRM_ARM_S
	autohide_wait = -1.0
	pinned = true
	_set_win_visible(true)
	_restore_os_window()
	win_visible = true
	win_alpha = 1.0
	_apply_window_alpha()
	_apply_passthrough(true)
	_ensure_on_top(true)
	# Показываем всплывающее окно. Окно чата НЕ открываем: вопрос задаётся
	# здесь, а чат можно открыть и потом — он в этом не участвует.
	_confirm_wake_main()
	# Показываем ПОВЕРХ АВАТАРА: аватар всегда «поверх всех», и его видно.
	# Отдельное окно Windows в живой сессии вперёд не выходило (владелец слышал
	# только звук), поэтому его больше не используем.
	_confirm_show_over_avatar()
	# Клавиатуру отдаём безопасной кнопке «Отмена»: случайный Enter ничего не
	# разрешит, а «взведение» первых CONFIRM_ARM_S секунд гасит клик, летевший
	# в это место экрана, пока окно поднималось.
	if confirm_no_btn != null:
		confirm_no_btn.grab_focus()
		_confirm_note("вопрос показан: панель видна=%s режим главного=%d" % [
		confirm_panel.visible, DisplayServer.window_get_mode()])
	confirm_deadline = Time.get_ticks_msec() / 1000.0 + CONFIRM_UI_TIMEOUT


func _confirm_answer(ok: bool) -> void:
	if confirm_id.is_empty():
		return
	# «Взведение»: первые 0,3 с нажатия не принимаем. Окно в этот момент только
	# что подняли поверх и поставили в фокус — клик, который уже «летел» в это
	# место экрана, иначе молча разрешил бы запись файла.
	if confirm_arm_left > 0.0:
		return
	var token := confirm_id
	_confirm_hide()
	var payload := {"type": "confirm_result", "id": token, "ok": ok}
	if confirm_send_callable.is_valid():
		confirm_send_callable.call(payload)
	else:
		ws.send_text(JSON.stringify(payload))
	_chat_append("[color=#%s][i]%s[/i][/color]" % [_chat_hex("muted"), "Вы разрешили" if ok else "Вы отменили"])


func _confirm_hide() -> void:
	confirm_id = ""
	confirm_deadline = 0.0
	confirm_hold = false
	confirm_arm_left = 0.0
	# Возвращаем обычный режим: окно больше не «пришпилено», а мышь снова
	# проходит сквозь силуэт (иначе после подтверждения окно навсегда осталось
	# бы ловить мышь всем прямоугольником).
	pinned = confirm_saved_pinned
	confirm_saved_pinned = false
	passthrough_dirty = true
	if confirm_panel != null:
		confirm_panel.visible = false
	_update_hint()


func _confirm_tick() -> void:
	# «Взведение» кнопок: считаем вниз, пока вопрос на экране.
	if confirm_arm_left > 0.0 and confirm_panel != null and confirm_panel.visible:
		confirm_arm_left = maxf(confirm_arm_left - get_process_delta_time(), 0.0)
	# Ядро снимет ожидание по своему таймауту; панель убираем сами, чтобы она
	# не висела с уже недействительным вопросом.
	if confirm_panel != null and confirm_panel.visible:
		# Пока вопрос не отвечен, он обязан оставаться на экране: если окно свернули
		# (Win+D, панель задач, автозапуск) — поднимаем обратно. Но НЕ каждый кадр:
		# иначе окно владельца выталкивалось наверх ~60 раз в секунду.
		var now := Time.get_ticks_msec() / 1000.0
		if confirm_wake_at <= 0.0 or now >= confirm_wake_at:
			confirm_wake_at = now + 2.0
			_confirm_wake_main()
	if confirm_panel != null and confirm_panel.visible and confirm_deadline > 0.0:
		if Time.get_ticks_msec() / 1000.0 > confirm_deadline:
			_confirm_hide()
			_chat_append("[color=#%s][i]Ответа не было — отменила[/i][/color]" % _chat_hex("muted"))


func _ensure_file_dialog() -> FileDialog:
	# Диалог — ВСТРОЕННЫЙ (use_native_dialog = false). Системный проводник в
	# отдельном окне чата не отдавал files_selected: файл выбирался, но до Кары
	# не доходил (живая проверка 04.11.2026, жалоба владельца). Встроенный диалог
	# сигнал отдаёт всегда, а фильтры и выбор нескольких файлов у него тоже есть.
	if chat_file_dialog == null:
		chat_file_dialog = FileDialog.new()
		chat_file_dialog.use_native_dialog = false
		chat_file_dialog.access = FileDialog.ACCESS_FILESYSTEM
		chat_file_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILES
		chat_file_dialog.title = "Что показать Каре"
		chat_file_dialog.filters = PackedStringArray(CHAT_FILE_FILTERS)
		chat_file_dialog.files_selected.connect(_chat_files_dropped)
		add_child(chat_file_dialog)
	return chat_file_dialog


func _chat_pick_files() -> void:
	_ensure_file_dialog().popup_centered()

func _chat_clear_files() -> void:
	chat_files = PackedStringArray()
	_chat_refresh_attach()

func _chat_strip_markup(text: String) -> String:
	# Модель иногда присылает вызов инструмента прямо в текст ответа
	# («<invoke name="browser">…»). Показывать это пользователю нельзя.
	# Раньше при малейшем подозрении на разметку возвращалось «Готово.» и терялся
	# ВЕСЬ человеческий текст ответа. Теперь вырезаем только саму разметку (как
	# ядро, core/speech.py::strip_tool_markup), а «Готово.» оставляем на случай,
	# когда от ответа не осталось ничего человеческого.
	if _chat_tool_tag_regex().search(text) == null:
		# Разметки нет — текст не трогаем вовсе (в том числе цифры и знаки).
		return text
	var cleaned := _chat_tool_tag_regex().sub(text, " ", true)
	cleaned = _chat_space_regex().sub(cleaned, " ", true).strip_edges()
	if cleaned.is_empty() or not _chat_has_letter(cleaned):
		return TOOL_MARKUP_FALLBACK
	# «read_file» после вырезания тегов — это имя функции, а не фраза.
	if _chat_tool_name_regex().search(cleaned) != null:
		return TOOL_MARKUP_FALLBACK
	return cleaned

func _chat_tool_tag_regex() -> RegEx:
	if chat_tool_tag_re == null:
		chat_tool_tag_re = RegEx.new()
		chat_tool_tag_re.compile(TOOL_TAG_PATTERN)
	return chat_tool_tag_re

func _chat_tool_name_regex() -> RegEx:
	if chat_tool_name_re == null:
		chat_tool_name_re = RegEx.new()
		chat_tool_name_re.compile(TOOL_NAME_ONLY_PATTERN)
	return chat_tool_name_re

func _chat_space_regex() -> RegEx:
	if chat_space_re == null:
		chat_space_re = RegEx.new()
		chat_space_re.compile("[ \\t]{2,}")
	return chat_space_re

func _chat_has_letter(text: String) -> bool:
	# Настоящий ответ всегда со словами; после вырезания разметки могли остаться
	# только кавычки, цифры и «>» — такие крохи в окне смысла не имеют.
	if chat_letter_re == null:
		chat_letter_re = RegEx.new()
		chat_letter_re.compile("[A-Za-zА-Яа-яЁё]")
	return chat_letter_re.search(text) != null


func _chat_refresh_attach() -> void:
	if chat_attach == null:
		return
	if chat_files.is_empty():
		chat_attach.visible = false
		if chat_attach_clear != null:
			chat_attach_clear.visible = false
		return
	var names: Array[String] = []
	for p in chat_files:
		names.append(String(p).get_file())
	chat_attach.text = "Вложения (%d): %s" % [chat_files.size(), ", ".join(names)]
	chat_attach.tooltip_text = "\n".join(names)
	chat_attach.visible = true
	if chat_attach_clear != null:
		chat_attach_clear.visible = true

func _chat_clear() -> void:
	# «Очистить»/контекстное меню: лог и сырой хвост — разом.
	if chat_log != null:
		chat_log.clear()
	chat_log_raw = ""

func _chat_status_tick() -> void:
	# Таймер ожидания: «Кара думает… 3 с» + пульсирующая точка (сама точка
	# пульсирует в ChatPulseDot._process). Скрывается, когда ход завершён.
	if chat_status_row == null:
		return
	if not chat_pending:
		if chat_status_row.visible:
			chat_status_row.visible = false
		return
	if not chat_status_row.visible:
		chat_status_row.visible = true
	var elapsed := maxf(0.0, float(Time.get_ticks_msec() - chat_status_since) / 1000.0)
	var text := "Кара думает… %d с" % int(elapsed)
	if chat_status_label != null and chat_status_label.text != text:
		chat_status_label.text = text

func _chat_status_hide() -> void:
	if chat_status_row != null and chat_status_row.visible:
		chat_status_row.visible = false

func _chat_append(line: String) -> void:
	if chat_log == null:
		return
	# Сырой BBCode последних строк: RichTextLabel.text его не хранит, а по нему
	# проверяются разметка ссылок и экранирование (e2e-сцена и глазами в отладке).
	chat_log_raw += line + "\n"
	if chat_log_raw.length() > CHAT_RAW_MAX:
		chat_log_raw = chat_log_raw.right(CHAT_RAW_KEEP)
	chat_log.append_text(line + "\n")
	# Старые абзацы выкидываем: иначе за долгую сессию лог растёт без предела.
	# remove_paragraph(p, count) снимает ровно count абзацев: с прежним «extra - 1»
	# в логе оставалась одна строка сверх лимита (лог замирал на 401).
	var extra := chat_log.get_paragraph_count() - CHAT_MAX_LINES
	if extra > 0:
		chat_log.remove_paragraph(0, extra)

func _chat_esc(s: String) -> String:
	# Литеральные скобки: в BBCode Godot это [lb]/[rb]. Форма «[[» НЕ работает —
	# проверено на 4.7.2: «[[b]» показывается как «[», теряя «b]» (текст владельца
	# с квадратными скобками молча портился).
	# Замены идут ЧЕРЕЗ ЗАГЛУШКУ: если сначала подставить «[lb]», второй replace
	# испортит его собственный «]» и получится «[lb[rb]».
	var t := s.replace("\u0001", "")
	t = t.replace("[", "\u0001")
	t = t.replace("]", "[rb]")
	return t.replace("\u0001", "[lb]")

# --- обычный текст → BBCode (абзацы, списки, заголовки, выделения) ----------
# Текст от ядра приходит ПРОСТЫМ текстом: абзацы, «- пункт», «1. пункт»,
# «# Заголовок», «**жирный**», «*курсив*», «`код`». RichTextLabel сам это не
# поймёт, поэтому конвертируем здесь — с обязательным экранированием: в тексте
# могут быть «[», «]», «&».

func _chat_bold_regex() -> RegEx:
	if chat_bold_re == null:
		chat_bold_re = RegEx.new()
		chat_bold_re.compile("\\*\\*([^*]+)\\*\\*")
	return chat_bold_re

func _chat_italic_regex() -> RegEx:
	if chat_italic_re == null:
		chat_italic_re = RegEx.new()
		chat_italic_re.compile("\\*([^*\\n]+)\\*")
	return chat_italic_re

func _chat_list_regex() -> RegEx:
	if chat_list_re == null:
		chat_list_re = RegEx.new()
		# Маркер списка: «-», «*», «•», «+» или номер с точкой/скобкой.
		chat_list_re.compile("^(\\s*)([-*•+]|\\d{1,3}[.)])\\s+(.*)$")
	return chat_list_re

func _chat_heading_regex() -> RegEx:
	if chat_heading_re == null:
		chat_heading_re = RegEx.new()
		chat_heading_re.compile("^(#{1,6})\\s+(.*)$")
	return chat_heading_re

func _chat_inline_marks(s: String) -> String:
	var t := s
	t = _chat_bold_regex().sub(t, "[b]$1[/b]", true)
	t = _chat_italic_regex().sub(t, "[i]$1[/i]", true)
	return t

func _chat_inline(s: String) -> String:
	# Экранируем ДО разметки, иначе «[» из текста станет тегом. Скобки — через
	# [lb]/[rb] (форма «[[» в Godot 4.7 теряет текст после скобки). Код разбираем
	# первым: внутри `...` звёздочки — это символы, а не курсив.
	var esc := _chat_esc(s)
	if not esc.contains("`"):
		return _chat_inline_marks(esc)
	var parts := esc.split("`")
	var out := ""
	for i in parts.size():
		if i % 2 == 1:
			out += "[code]%s[/code]" % parts[i]
		else:
			out += _chat_inline_marks(parts[i])
	return out

func _chat_bbcode(text: String) -> String:
	# Абзацы разделяем ПУСТОЙ строкой, строки одного абзаца — обычным переводом
	# строки. Список держим ПЛОТНЫМ: если модель поставила пустую строку между
	# пунктами, список не должен разваливаться на отдельные абзацы (иначе
	# нумерация теряет смысл). Заголовок — отдельный блок, жирным и крупнее.
	var normalized := text.replace("\r\n", "\n").replace("\r", "\n")
	var lines := normalized.split("\n")
	var blocks: Array[String] = []
	var para: Array[String] = []
	var items: Array[String] = []
	for raw: String in lines:
		var line := raw.strip_edges(false, true)
		if line.strip_edges().is_empty():
			if not para.is_empty():
				blocks.append("\n".join(para))
				para = []
			# Список НЕ закрываем: после пустой строки может идти следующий пункт.
			continue
		var head := _chat_heading_regex().search(line)
		if head != null:
			if not para.is_empty():
				blocks.append("\n".join(para))
				para = []
			if not items.is_empty():
				blocks.append("\n".join(items))
				items = []
			var level := (head.get_string(1) as String).length()
			var size := chat_font_size + clampi(4 - level, 1, 3)
			blocks.append("[b][font_size=%d]%s[/font_size][/b]" % [size, _chat_inline(head.get_string(2))])
			continue
		var item := _chat_list_regex().search(line)
		if item != null:
			if not para.is_empty():
				blocks.append("\n".join(para))
				para = []
			var marker := item.get_string(2)
			var body := _chat_inline(item.get_string(3))
			# Отступ двумя пробелами + маркер: строка списка не сливается с текстом.
			# Номер/маркер сохраняем как есть — «1.» остаётся «1.», «-» остаётся «-».
			items.append("  %s %s" % [marker, body])
			continue
		if not items.is_empty():
			blocks.append("\n".join(items))
			items = []
		para.append(_chat_inline(line))
	if not para.is_empty():
		blocks.append("\n".join(para))
	if not items.is_empty():
		blocks.append("\n".join(items))
	return "\n\n".join(blocks)

func _chat_url_regex() -> RegEx:
	if chat_url_re == null:
		chat_url_re = RegEx.new()
		# Только http/https, регистр не важен, без пробелов и переводов строк.
		chat_url_re.compile("(?i)^https?://[^\\s]+$")
	return chat_url_re

func _chat_is_http_url(url: String) -> bool:
	var u := url.strip_edges()
	return not u.is_empty() and _chat_url_regex().search(u) != null

func _chat_clean_field(s: String) -> String:
	# Данные приходят извне: скобки BBCode и переводы строк не должны ломать разметку.
	return s.replace("[", "").replace("]", "").replace("\r", " ").replace("\n", " ").strip_edges()

func _chat_link_markup(url: String, title: String) -> String:
	var clean_url := _chat_clean_field(url)
	var clean_title := _chat_clean_field(title)
	if clean_title.is_empty():
		clean_title = clean_url
	if clean_title.is_empty():
		return ""
	if not _chat_is_http_url(clean_url):
		# Заведомо битый адрес показываем обычным текстом, без тега url.
		if clean_url.is_empty() or clean_title == clean_url:
			return _chat_esc(clean_title)
		return "%s (%s)" % [_chat_esc(clean_title), _chat_esc(clean_url)]
	return "[url=%s]%s[/url]" % [clean_url, _chat_esc(clean_title)]

func _chat_show(msg: Dictionary) -> void:
	# Окно показываем сами, но фокус не забираем: пользователь может печатать
	# в другом приложении. Диалог всегда поверх остальных окон, кроме паузы
	# «поверх всех» (пока открыто меню трея).
	_chat_open(false)
	if chat_win != null:
		chat_win.always_on_top = not topmost_paused
	# Считаем абзацы до и после: в chat_shown уходит честное «блок реально
	# добавлен в лог», а не только «окно видно» (пустой показ не успех).
	var paras_before := 0
	if chat_log != null:
		paras_before = chat_log.get_paragraph_count()
	# Типы полей проверяем: null/число/объект вместо строки просто игнорируются.
	var title: Variant = msg.get("title", "")
	if title is String and not (title as String).strip_edges().is_empty():
		_chat_append("[b][color=#%s]%s[/color][/b]" % [_chat_hex("title"), _chat_esc((title as String).strip_edges())])
	var text: Variant = msg.get("text", "")
	if text is String and not (text as String).strip_edges().is_empty():
		# Обычный текст → BBCode: абзацы отделяются пустой строкой, списки и
		# заголовки показываются структурой, а не звёздочками (жалоба владельца
		# на «сплошное полотно»).
		_chat_append(_chat_bbcode(text as String))
	var links: Variant = msg.get("links")
	if links is Array:
		for item: Variant in (links as Array):
			if not (item is Dictionary):
				continue
			var d := item as Dictionary
			var raw_url: Variant = d.get("url", "")
			# url не строкой (число, массив, объект) — битый элемент, пропускаем.
			if not (raw_url is String):
				continue
			var raw_title: Variant = d.get("title", "")
			var link_title := raw_title as String if raw_title is String else ""
			if (raw_url as String).strip_edges().is_empty() and link_title.strip_edges().is_empty():
				continue
			_chat_append("• " + _chat_link_markup(raw_url as String, link_title))
	var note: Variant = msg.get("note", "")
	if note is String and not (note as String).strip_edges().is_empty():
		_chat_append("[color=#%s][i]%s[/i][/color]" % [_chat_hex("muted"), _chat_esc((note as String).strip_edges())])
	# Показ по команде обязан быть виден немедленно: снимаем выделение и листаем
	# к концу даже если владелец держал текст выделенным («текст не доехал»).
	_chat_scroll_end(true)
	# Показать ЧЕСТНО: окно должно быть в видимой области и поверх других, а если
	# ядро дало id — подтверждаем показ после реальной отрисовки (см. ниже).
	_chat_raise_visible()
	var show_id := ""
	var raw_id: Variant = msg.get("id", "")
	if raw_id is String:
		show_id = (raw_id as String).strip_edges()
	var appended := 0
	if chat_log != null:
		appended = chat_log.get_paragraph_count() - paras_before
	if not show_id.is_empty():
		_report_chat_shown(show_id, appended)

func _chat_raise_visible() -> void:
	# Владелец: окно появляется позади других или вне видимой области, а Кара
	# при этом говорит «показала». Возвращаем в рабочую область экрана, поднимаем
	# и даём фокус (кроме паузы «поверх всех» — пока открыто меню трея).
	if chat_win == null:
		return
	var screens := DisplayServer.get_screen_count()
	if screens > 0:
		var pos := chat_win.position
		var size := chat_win.size
		var screen := DisplayServer.window_get_current_screen()
		if screen < 0 or screen >= screens:
			screen = 0
		for i in screens:
			if DisplayServer.screen_get_usable_rect(i).has_point(pos + size / 2):
				screen = i
				break
		var bounds := DisplayServer.screen_get_usable_rect(screen)
		var max_x := maxi(bounds.position.x, bounds.end.x - size.x)
		var max_y := maxi(bounds.position.y, bounds.end.y - size.y)
		chat_win.position = Vector2i(
			clampi(pos.x, bounds.position.x, max_x),
			clampi(pos.y, bounds.position.y, max_y)
		)
	chat_win.always_on_top = not topmost_paused
	chat_win.move_to_foreground()

func _report_chat_shown(id: String, appended: int = 0) -> void:
	# Подтверждаем показ ТОЛЬКО после того, как кадр реально нарисован: иначе
	# Кара скажет «показала», а окна на экране нет. Без поля id не отвечаем
	# вовсе (старый вызов ядра). ok — это «окно видно И блок попал в лог»:
	# appended считает добавленные абзацы (_chat_show), поэтому пустой показ
	# честно вернёт ok=false, и ядро не пообещает того, чего нет на экране.
	# Свёрнутое окно тоже НЕ «видно»: ok=false, а факт (focused/minimized) ядро
	# различает — «отправила» и «на экране перед человеком» не одно и то же.
	await RenderingServer.frame_post_draw
	var ok := false
	var rect := Rect2i()
	var focused := false
	var minimized := false
	if chat_win != null and chat_win.visible:
		rect = Rect2i(chat_win.position, chat_win.size)
		var wid := chat_win.get_window_id()
		if DisplayServer.get_screen_count() > 0 and wid != 0:
			focused = DisplayServer.window_is_focused(wid)
			minimized = DisplayServer.window_get_mode(wid) == DisplayServer.WINDOW_MODE_MINIMIZED
		ok = (
			wid != 0
			and rect.size.x > 0 and rect.size.y > 0
			and appended > 0
			and not minimized
		)
	chat_shown_rect = rect
	chat_shown_reports += 1
	var payload := {
		"type": "chat_shown",
		"id": id,
		"ok": ok,
		"rect": [rect.position.x, rect.position.y, rect.size.x, rect.size.y],
		"appended": appended,
		"focused": focused,
		"minimized": minimized,
	}
	if chat_shown_send_callable.is_valid():
		chat_shown_send_callable.call(payload)
	elif ws != null and ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
		ws.send_text(JSON.stringify(payload))

func _chat_meta_clicked(meta: Variant) -> void:
	# Адрес берём из meta, а не из видимого текста подписи.
	var url := str(meta).strip_edges()
	if _chat_is_http_url(url):
		_chat_open_external(url)
		return
	# file:, javascript:, data:, mailto: и прочие схемы не открываем.
	push_warning("[chat] ссылка отклонена (разрешены только http/https): " + url)
	_chat_append("[color=#%s][i]Ссылка не открыта (разрешены только http/https): %s[/i][/color]" % [_chat_hex("error"), _chat_esc(url)])
	_chat_scroll_end()

func _chat_open_external(url: String) -> void:
	if shell_open_callable.is_valid():
		shell_open_callable.call(url)
	else:
		OS.shell_open(url)

func _chat_scroll_end(force: bool = false) -> void:
	if chat_log == null:
		return
	# Пока у владельца выделен текст, вид не уводим: иначе выделение «уезжает»
	# вместе с прокруткой (жалоба на выделение мышью). Явный показ (force) —
	# исключение: новый блок обязан быть виден, выделение снимаем.
	if _chat_has_selection():
		if not force:
			return
		chat_log.deselect()
	chat_log.scroll_following = true
	# Явная прокрутка: если пользователь листал вверх, одного scroll_following мало.
	var last_line := chat_log.get_line_count() - 1
	if last_line > 0:
		chat_log.scroll_to_line(last_line)


# --- внутренние классы -------------------------------------------------------

class ChatPulseDot extends Control:
	#: Пульсирующая точка строки статуса («Кара думает…»): «дышит», пока идёт
	#: ход. Рисуем сами — готового индикатора в окне чата нет.
	var color := Color(0.55, 0.68, 1.0)
	var _t := 0.0

	func _process(delta: float) -> void:
		if not is_visible_in_tree():
			return
		_t += delta
		queue_redraw()

	func _draw() -> void:
		var c := size * 0.5
		var ph := 0.5 + 0.5 * sin(_t * 4.2)
		var r := 3.4 + 2.2 * ph
		draw_circle(c, r + 4.5, Color(color, 0.10 + 0.18 * ph))
		draw_circle(c, r, Color(color, 0.55 + 0.45 * ph))
