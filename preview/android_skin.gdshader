shader_type spatial;
render_mode depth_draw_opaque;

uniform sampler2D base_tex : source_color, filter_linear_mipmap;
uniform sampler2D normal_tex : hint_normal, filter_linear_mipmap, source_color;
uniform sampler2D spec_tex : source_color, filter_linear_mipmap;
uniform vec4 base_tint : source_color = vec4(1.0);
uniform vec4 pale_color : source_color = vec4(0.9, 0.94, 1.0, 1.0);
uniform float pale_mix : hint_range(0.0, 1.0) = 0.45;
uniform float rim_strength : hint_range(0.0, 2.0) = 0.6;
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
	// Спекуляр по карте модели: блеск на носу/скулах/губах, как задумано
	// авторами RocketBox. Плюс лёгкий wrap-lighting (сглаженный терминатор
	// света) — кожа перестаёт выглядеть пластиком.
	float spec = texture(spec_tex, UV).r;
	ROUGHNESS = mix(0.6, 0.32, pale_mix) * mix(1.0, clamp(1.0 - spec, 0.25, 1.0), 0.85);
	METALLIC = 0.0;
	SPECULAR = mix(0.3, 0.85, spec);
	// Wrap-lighting: диффуз поднимается у терминатора (N·L -0.25..1 вместо 0..1).
	// В spatial-шейдере управляем через EMISSION-подсветку от rim-компоненты:
	// мягкое «просвечивание» краёв лица без второй карты.
	float fres = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 3.0);
	float wrap = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 1.5);
	EMISSION = pale_color.rgb * (fres * rim_strength + wrap * 0.06);
}
