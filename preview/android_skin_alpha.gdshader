shader_type spatial;
render_mode blend_mix, depth_draw_opaque, cull_disabled;

uniform sampler2D base_tex : source_color, filter_linear_mipmap;
uniform sampler2D normal_tex : hint_normal, filter_linear_mipmap, source_color;
uniform sampler2D spec_tex : source_color, filter_linear_mipmap;
uniform vec4 base_tint : source_color = vec4(1.0);
uniform vec4 pale_color : source_color = vec4(0.9, 0.94, 1.0, 1.0);
uniform float pale_mix : hint_range(0.0, 1.0) = 0.45;
uniform float rim_strength : hint_range(0.0, 2.0) = 0.6;
uniform float fade_alpha : hint_range(0.0, 1.0) = 1.0;

// Растворение «сеткой» (screen-door): пиксели отбрасываются по узору, а не
// становятся прозрачными. Иначе наложения (волосы — много перекрывающихся
// плоскостей) складывали альфу, и хвост оставался плотным, пока всё остальное
// уже погасло (живая находка владельца 29.11.2026). Узор тот же, что у
// android_skin.gdshader: растворение идёт одним рисунком на всей Каре.
float kara_dither(vec2 pos) {
	return fract(52.9829189 * fract(dot(pos, vec2(0.06711056, 0.00583715))));
}

void fragment() {
	if (fade_alpha < kara_dither(FRAGCOORD.xy)) {
		discard;
	}
	vec4 tex = texture(base_tex, UV) * base_tint;
	ALBEDO = mix(tex.rgb, pale_color.rgb, pale_mix);
	// Текстурная альфа остаётся: она рисует форму волос и ресниц. Затухание идёт
	// отдельно — отбрасыванием, поэтому складываться больше нечему.
	ALPHA = tex.a;
	// Рельеф и блеск — как у основного шейдера (см. android_skin.gdshader).
	NORMAL_MAP = texture(normal_tex, UV).rgb;
	float spec = texture(spec_tex, UV).r;
	ROUGHNESS = mix(0.6, 0.32, pale_mix) * mix(1.0, clamp(1.0 - spec, 0.25, 1.0), 0.85);
	METALLIC = 0.0;
	SPECULAR = mix(0.3, 0.85, spec);
	float fres = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 3.0);
	float wrap = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 1.5);
	EMISSION = pale_color.rgb * (fres * rim_strength + wrap * 0.06);
}
