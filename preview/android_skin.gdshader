shader_type spatial;
render_mode depth_draw_opaque;

uniform sampler2D base_tex : source_color, filter_linear_mipmap;
uniform sampler2D normal_tex : hint_normal, filter_linear_mipmap;
uniform sampler2D spec_tex : filter_linear_mipmap;
uniform vec4 base_tint : source_color = vec4(1.0);
uniform vec4 pale_color : source_color = vec4(0.9, 0.94, 1.0, 1.0);
uniform float pale_mix : hint_range(0.0, 1.0) = 0.45;
uniform float rim_strength : hint_range(0.0, 2.0) = 0.12;
uniform float fade_alpha : hint_range(0.0, 1.0) = 1.0;

// Растворение «сеткой» (screen-door): при затухании пиксели ОТБРАСЫВАЮТСЯ по
// узору, а не становятся прозрачными. Раньше альфа смешивалась, и там, где слои
// накладывались (волосы, кисти поверх тела), она складывалась: хвост волос
// оставался почти плотным, пока Кара уже почти исчезла — живая находка владельца
// 29.11.2026. Интерливный шум — дешёвый и без полос.
float kara_dither(vec2 pos) {
	return fract(52.9829189 * fract(dot(pos, vec2(0.06711056, 0.00583715))));
}

void fragment() {
	if (fade_alpha < kara_dither(FRAGCOORD.xy)) {
		discard;
	}
	vec3 tex = texture(base_tex, UV).rgb * base_tint.rgb;
	ALBEDO = mix(tex, pale_color.rgb, pale_mix);
	// Рельеф из normal-карты модели (f001_head_normal / f001_body_normal):
	// губы, веки, ноздри получают объём — на портретной дистанции это главная
	// потеря реализма, карты лежали рядом, а рендер их не читал.
	NORMAL_MAP = texture(normal_tex, UV).rgb;
	// Спекуляр — УМЕРЕННЫЙ. Прошлая версия роняла ROUGHNESS до ~0,15 на
	// блестящих участках: яркое пятно света прыгало по лицу при каждом
	// микродвижении головы (дыхание, саккады) — владелец видел «скачущее
	// освещение». Теперь roughness не опускается ниже 0.42, влияние карты
	// смягчено вдвое, базовый SPECULAR — умеренный; объём остаётся, строб
	// уходит.
	float spec = texture(spec_tex, UV).r;
	ROUGHNESS = mix(0.62, 0.5, pale_mix) - spec * 0.08;
	ROUGHNESS = clamp(ROUGHNESS, 0.42, 0.7);
	METALLIC = 0.0;
	SPECULAR = 0.42;
	// Wrap-lighting: мягкое «просвечивание» краёв лица без второй карты.
	// Раньше здесь был pale_color (холодный бело-голубой) при rim_strength 0,6 —
	// на контуре получался заметный синий ореол, силуэт «вырезался» (находка
	// владельца 18.12.2026). Теперь край подсвечивает КОНТРОВОЙ свет, а
	// собственное свечение шейдера — тёплое и слабое (имитация SSS).
	float fres = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 3.0);
	EMISSION = vec3(1.0, 0.93, 0.85) * (fres * rim_strength + (1.0 - fres) * 0.03);
}
