"""Convert Mixamo-skeleton FBX files to compact pose-sequence JSON with Blender.

    python fbx_to_json.py pairs.tsv                      # with Blender's Python module: pip install bpy
    blender -b --python fbx_to_json.py -- pairs.tsv      # or with a Blender install

pairs.tsv has one "<source.fbx>\t<target.json>\t<clip name>" per line.

Each file is cleaned and normalized with fbx_to_glb.py (standard Mixamo bone
names, helper bones removed and re-baked, Y-up glTF/Three.js coordinate space),
then extracted into a lightweight JSON pose sequence suitable for web players
(Three.js / Babylon.js) and ML pipelines (NumPy / PyTorch):

    {
      "id":       "SG ASL Gaffe 2026-11-27",
      "skeleton": "mixamo",
      "yup":      true,
      "fps":      60,
      "frames":   181,
      "duration": 3.0,
      "bones":    ["mixamorig:Hips", ...],
      "parents":  [-1, 0, ...],
      "rest":     {"mixamorig:Hips": {"t": [x,y,z], "q": [x,y,z,w]}, ...},
      "hips_pos": [x0, y0, z0, ...],
      "quats":    {"mixamorig:Hips": [x0, y0, z0, w0, ...], ...}
    }

Quaternions use standard glTF / Three.js [x, y, z, w] order, rounded to 4
decimal places. Files that fail are listed on stderr and in "<pairs.tsv>.failed",
and the rest carry on.
"""

import json
import struct
import sys
import tempfile
import traceback
from pathlib import Path

COMPONENT_FMT = {
    5120: ("b", 1),   # BYTE
    5121: ("B", 1),   # UNSIGNED_BYTE
    5122: ("h", 2),   # SHORT
    5123: ("H", 2),   # UNSIGNED_SHORT
    5125: ("I", 4),   # UNSIGNED_INT
    5126: ("f", 4),   # FLOAT
}
TYPE_COUNTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def _read_accessor(gltf: dict, bin_chunk: bytes, idx: int) -> list:
    acc = gltf["accessors"][idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    fmt_char, comp_size = COMPONENT_FMT[acc["componentType"]]
    num_comp = TYPE_COUNTS[acc["type"]]
    count = acc["count"]
    elem_size = comp_size * num_comp
    stride = bv.get("byteStride") or elem_size
    base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    unpack_fmt = "<" + fmt_char * num_comp
    out = []
    for i in range(count):
        off = base + i * stride
        vals = struct.unpack_from(unpack_fmt, bin_chunk, off)
        out.append(vals[0] if num_comp == 1 else vals)
    return out


def _round_flat(items, decimals: int = 4) -> list[float]:
    flat = []
    for v in items:
        for c in v:
            r = round(float(c), decimals)
            flat.append(0.0 if r == 0.0 else r)
    return flat


def _resample_vec(src_t: list[float], src_v: list, dst_t: list[float], is_quat: bool) -> list:
    """Resample a glTF channel onto `dst_t` (handles constant/optimized 2-key tracks)."""
    if len(src_t) == len(dst_t) and all(abs(a - b) < 1e-4 for a, b in zip(src_t, dst_t)):
        return src_v
    if len(src_v) == 1:
        return [src_v[0]] * len(dst_t)
    out = []
    j = 0
    n = len(src_t)
    for t in dst_t:
        while j + 1 < n - 1 and src_t[j + 1] < t:
            j += 1
        t0, t1 = src_t[j], src_t[j + 1]
        v0, v1 = src_v[j], src_v[j + 1]
        if t <= t0 or t1 <= t0:
            out.append(v0)
        elif t >= t1:
            out.append(v1)
        else:
            alpha = (t - t0) / (t1 - t0)
            if is_quat:
                dot = sum(a * b for a, b in zip(v0, v1))
                if dot < 0.0:
                    v1 = tuple(-b for b in v1)
                q = tuple(a * (1.0 - alpha) + b * alpha for a, b in zip(v0, v1))
                norm = sum(c * c for c in q) ** 0.5
                out.append(tuple(c / norm for c in q) if norm > 1e-8 else v0)
            else:
                out.append(tuple(a * (1.0 - alpha) + b * alpha for a, b in zip(v0, v1)))
    return out


def extract_glb_bytes(raw: bytes, clip: str) -> dict:
    """Parse an in-memory .glb byte buffer (pure Python stdlib, no Blender needed) into a pose dict."""
    magic, _ver, _total = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF":
        raise RuntimeError("invalid GLB header")

    offset = 12
    gltf = None
    bin_chunk = b""
    while offset + 8 <= len(raw):
        chunk_len, chunk_type = struct.unpack_from("<I4s", raw, offset)
        chunk_data = raw[offset + 8: offset + 8 + chunk_len]
        offset += 8 + chunk_len
        if chunk_type == b"JSON":
            gltf = json.loads(chunk_data.decode("utf-8"))
        elif chunk_type == b"BIN\x00":
            bin_chunk = chunk_data
    if gltf is None:
        raise RuntimeError("missing JSON chunk in GLB")

    nodes = gltf.get("nodes", [])
    parent_node: dict[int, int] = {}
    for pi, node in enumerate(nodes):
        for ci in node.get("children", []):
            parent_node[ci] = pi

    # Collect Mixamo bones in hierarchy order starting from mixamorig:Hips.
    mixamo_nodes = [i for i, n in enumerate(nodes) if n.get("name", "").startswith("mixamorig:")]
    if not mixamo_nodes:
        raise RuntimeError("no Mixamo bones found in exported GLB")
    node_to_bone = {ni: bi for bi, ni in enumerate(mixamo_nodes)}
    bones = [nodes[ni]["name"] for ni in mixamo_nodes]
    parents = []
    rest = {}
    for ni in mixamo_nodes:
        p = parent_node.get(ni)
        while p is not None and p not in node_to_bone:
            p = parent_node.get(p)
        parents.append(node_to_bone[p] if p is not None else -1)
        node = nodes[ni]
        t = [round(float(x), 5) for x in node.get("translation", [0.0, 0.0, 0.0])]
        q = [round(float(x), 5) for x in node.get("rotation", [0.0, 0.0, 0.0, 1.0])]
        rest[node["name"]] = {"t": t, "q": q}

    anims = gltf.get("animations", [])
    if not anims:
        raise RuntimeError("no animation in exported GLB")
    anim = anims[0]
    samplers = anim["samplers"]

    raw_hips: tuple[list[float], list] | None = None
    raw_quats: dict[str, tuple[list[float], list]] = {}
    times: list[float] = []

    for ch in anim["channels"]:
        target = ch["target"]
        ni = target.get("node")
        if ni is None or ni not in node_to_bone:
            continue
        bname = nodes[ni]["name"]
        path = target["path"]
        sampler = samplers[ch["sampler"]]
        if path == "rotation":
            ch_t = _read_accessor(gltf, bin_chunk, sampler["input"])
            ch_v = _read_accessor(gltf, bin_chunk, sampler["output"])
            raw_quats[bname] = (ch_t, ch_v)
            if len(ch_t) > len(times):
                times = ch_t
        elif path == "translation" and bname == "mixamorig:Hips":
            ch_t = _read_accessor(gltf, bin_chunk, sampler["input"])
            ch_v = _read_accessor(gltf, bin_chunk, sampler["output"])
            raw_hips = (ch_t, ch_v)
            if len(ch_t) > len(times):
                times = ch_t

    if not times or "mixamorig:Hips" not in raw_quats:
        raise RuntimeError("missing Mixamo rotation tracks")

    hips_pos = _round_flat(_resample_vec(raw_hips[0], raw_hips[1], times, is_quat=False), 4) if raw_hips else []
    quats = {
        b: _round_flat(_resample_vec(raw_quats[b][0], raw_quats[b][1], times, is_quat=True), 4)
        for b in bones if b in raw_quats
    }

    frames = len(times)
    duration = round(float(times[-1] - times[0]), 4) if frames > 1 else 0.0
    if frames > 1 and duration > 0:
        fps = max(1, int(round((frames - 1) / duration)))
    else:
        fps = 60

    # Check if frame times are uniform at `fps`; include explicit `times` only if not.
    uniform = frames <= 1 or all(abs((times[i] - times[0]) - i / fps) < 2e-3 for i in range(frames))

    payload = {
        "id": clip,
        "skeleton": "mixamo",
        "yup": True,
        "fps": fps,
        "frames": frames,
        "duration": duration,
        "bones": bones,
        "parents": parents,
        "rest": rest,
        "hips_pos": hips_pos,
        "quats": quats,
    }
    if not uniform:
        payload["times"] = [round(float(t - times[0]), 4) for t in times]
    return payload


def _extract_glb_to_json(glb_path: Path, clip: str) -> dict:
    return extract_glb_bytes(glb_path.read_bytes(), clip)


def convert(src: str, dst: str, clip: str) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fbx_to_glb

    with tempfile.TemporaryDirectory() as tmp:
        glb_path = Path(tmp) / "clip.glb"
        fbx_to_glb.convert(src, str(glb_path), clip)
        payload = _extract_glb_to_json(glb_path, clip)
    dst_path = Path(dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


def main() -> int:
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    pairs = Path(args[0])
    jobs = [line.split("\t") for line in pairs.read_text(encoding="utf-8").splitlines() if line.strip()]
    failed = []
    for src, dst, clip in jobs:
        try:
            convert(src, dst, clip)
        except Exception as e:
            failed.append(f"{src}\t{e}")
            print(f"FAILED {Path(src).name}: {e}", file=sys.stderr)
            traceback.print_exc(limit=1)
    Path(str(pairs) + ".failed").write_text("\n".join(failed) + ("\n" if failed else ""), encoding="utf-8")
    print(f"Converted {len(jobs) - len(failed)} of {len(jobs)} files")
    return 1 if jobs and len(failed) == len(jobs) else 0


if __name__ == "__main__":
    sys.exit(main())
