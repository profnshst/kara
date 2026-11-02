extends SceneTree


func _initialize() -> void:
	var path := "res://assets/models/candidates/rocketbox/Female_Adult_01_facial.fbx"
	var packed: PackedScene = load(path)
	if packed == null:
		print("LOAD FAILED: " + path)
		quit(1)
		return
	var inst := packed.instantiate()
	root.add_child(inst)
	for mi: MeshInstance3D in inst.find_children("*", "MeshInstance3D", true, false):
		var m := mi.mesh
		if m == null:
			continue
		print(
			"MESH %s surfaces=%d shapes=%d" % [mi.name, m.get_surface_count(), m.get_blend_shape_count()]
		)
		if m.get_blend_shape_count() > 0:
			var names := PackedStringArray()
			for i in m.get_blend_shape_count():
				names.append(m.get_blend_shape_name(i))
			print("  names: " + ", ".join(names))
		for s in m.get_surface_count():
			var mat := mi.get_active_material(s)
			if mat == null:
				continue
			var info := "  surf %d: %s" % [s, mat.get_class()]
			if mat is StandardMaterial3D:
				var sm := mat as StandardMaterial3D
				info += " transparency=%d cull=%d" % [sm.transparency, sm.cull_mode]
			print(info)
	for sk: Skeleton3D in inst.find_children("*", "Skeleton3D", true, false):
		var bone_names := PackedStringArray()
		for i in sk.get_bone_count():
			bone_names.append(sk.get_bone_name(i))
		print("SKEL %s bones=%d" % [sk.name, sk.get_bone_count()])
		print("  bones: " + ", ".join(bone_names))
	quit(0)
