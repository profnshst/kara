shader_type spatial;
render_mode blend_mix, depth_draw_opaque, cull_disabled;

uniform sampler2D base_tex : source_color, filter_linear_mipmap;
uniform vec4 base_tint : source_color = vec4(1.0);
uniform vec4 pale_color : source_color = vec4(0.9, 0.94, 1.0, 1.0);
uniform float pale_mix : hint_range(0.0, 1.0) = 0.45;
uniform float rim_strength : hint_range(0.0, 2.0) = 0.6;
uniform float fade_alpha : hint_range(0.0, 1.0) = 1.0;

void fragment() {
	vec4 tex = texture(base_tex, UV) * base_tint;
	ALBEDO = mix(tex.rgb, pale_color.rgb, pale_mix);
	ALPHA = tex.a * fade_alpha;
	float fres = pow(1.0 - clamp(dot(normalize(NORMAL), normalize(VIEW)), 0.0, 1.0), 3.0);
	EMISSION = pale_color.rgb * fres * rim_strength * fade_alpha;
	ROUGHNESS = mix(0.6, 0.32, pale_mix);
	METALLIC = 0.0;
}
