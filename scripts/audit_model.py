import json
import struct
import sys


def load_gltf(path):
    with open(path, "rb") as f:
        data = f.read()
    magic, _ver, length = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise SystemExit(f"{path}: not a glTF binary container")
    off = 12
    js = None
    while off < length:
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        chunk = data[off : off + clen]
        off += clen
        if ctype == 0x4E4F534A:
            js = json.loads(chunk.decode("utf-8"))
    if js is None:
        raise SystemExit(f"{path}: no JSON chunk")
    return js


EYE_HINTS = ("eye", "oculo", "ocul")


def main(path):
    g = load_gltf(path)
    print(f"=== {path}")
    print(f"generator: {g.get('asset', {}).get('generator', '?')}")
    exts = list((g.get("extensions") or {}).keys())
    print(f"extensions: {exts if exts else '-'}")

    acc = g.get("accessors", [])
    meshes = g.get("meshes", [])
    node_mesh_name = {}
    for i, n in enumerate(g.get("nodes", [])):
        if "mesh" in n:
            node_mesh_name.setdefault(n["mesh"], []).append(n.get("name", f"node{i}"))

    total_verts = 0
    total_tris = 0
    morph_meshes = []
    for i, m in enumerate(meshes):
        names = (m.get("extras") or {}).get("targetNames")
        mverts = mtris = 0
        targets = 0
        for p in m.get("primitives", []):
            pi = p.get("attributes", {}).get("POSITION")
            if pi is not None:
                mverts += acc[pi].get("count", 0)
            if "indices" in p:
                mtris += acc[p["indices"]].get("count", 0) // 3
            targets = max(targets, len(p.get("targets", [])))
        total_verts += mverts
        total_tris += mtris
        if targets:
            morph_meshes.append(
                {
                    "mesh": i,
                    "name": node_mesh_name.get(i, m.get("name", "?")),
                    "targets": targets,
                    "names": names[:60] if names else None,
                    "verts": mverts,
                }
            )

    print(f"meshes: {len(meshes)}, verts: {total_verts}, tris: {total_tris}")
    print(f"materials: {len(g.get('materials', []))}, images: {len(g.get('images', []))}")
    print(f"animations: {len(g.get('animations', []))}")
    if morph_meshes:
        for mm in morph_meshes:
            print(
                f"morph mesh {mm['mesh']} ({mm['name']}): {mm['targets']} targets, {mm['verts']} verts"
            )
            if mm["names"]:
                print("  names:", ", ".join(mm["names"]))
    else:
        print("morph meshes: NONE")

    skins = g.get("skins", [])
    for si, s in enumerate(skins):
        names = [g["nodes"][j].get("name", f"j{j}") for j in s.get("joints", [])]
        low = [n.lower() for n in names]
        eyes = [
            names[i]
            for i, n in enumerate(low)
            if any(h in n for h in EYE_HINTS) and ("l" in n[-4:] or "r" in n[-4:] or n.endswith("eye"))
        ]
        print(f"skin {si}: {len(names)} joints")
        print("  eye-ish joints:", ", ".join(eyes) if eyes else "NONE")
        for n in names:
            if "eye" in n.lower() or "head" in n.lower():
                print(f"    - {n}")

    for key in ("VRM", "VRMC_vrm"):
        v = (g.get("extensions") or {}).get(key)
        if not v:
            continue
        print(f"VRM ext: {key}")
        if key == "VRM":
            groups = ((v.get("blendShapeMaster") or {}).get("blendShapeGroups")) or []
            print(f"  blendShapeGroups: {len(groups)}")
            presets = {}
            for gr in groups:
                p = gr.get("presetName") or gr.get("name") or f"custom:{gr.get('id')}"
                nb = len(gr.get("binds", []))
                presets[p] = presets.get(p, 0) + nb
            for p, nb in presets.items():
                print(f"    {p}: {nb} bind(s)")
        else:
            ex = v.get("expressions") or {}
            presets = ex.get("preset") or {}
            customs = ex.get("custom") or {}
            print(f"  preset expressions: {sorted(presets.keys())}")
            print(f"  custom expressions: {sorted(customs.keys())[:30]}")
    return 0


if __name__ == "__main__":
    for p in sys.argv[1:]:
        rc = main(p)
        print()
    sys.exit(rc)
