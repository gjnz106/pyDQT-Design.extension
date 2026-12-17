# -*- coding: utf-8 -*-
"""Minimal binary glTF (.glb) writer for the DQT Flyover export.

Pure Python, no Revit dependency, so it can be tested outside Revit.
Works in IronPython 2.7 (uses .NET for fast float/int packing) and in
CPython 2/3 (falls back to the array module).
"""
import json
import struct

try:  # IronPython inside Revit
    import System
    from System.IO import FileStream, FileMode, BinaryWriter
    from System.Text import Encoding
    _NET = True
except ImportError:
    _NET = False

FLOAT = 5126
UINT = 5125
ARRAY_BUFFER = 34962
ELEMENT_ARRAY_BUFFER = 34963


def _srgb_to_linear(c):
    c = max(0.0, min(1.0, float(c)))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


class _Out(object):
    """Tiny writer with a .NET backend (IronPython) and a file backend (CPython)."""

    def __init__(self, path):
        if _NET:
            self._fs = FileStream(path, FileMode.Create)
            self._bw = BinaryWriter(self._fs)
        else:
            self._f = open(path, "wb")

    def u32(self, v):
        if _NET:
            self._bw.Write(System.UInt32(v))
        else:
            self._f.write(struct.pack("<I", v))

    def raw(self, data):
        if _NET:
            self._bw.Write(data)
        else:
            self._f.write(data)

    def close(self):
        if _NET:
            self._bw.Flush()
            self._bw.Close()
            self._fs.Close()
        else:
            self._f.close()


def _pack(values, kind):
    """kind 'f' = float32, 'I' = uint32. Returns (payload, byte_length)."""
    n = len(values)
    if _NET:
        if kind == "f":
            arr = System.Array[System.Single](values)
        else:
            arr = System.Array[System.UInt32](values)
        out = System.Array.CreateInstance(System.Byte, n * 4)
        System.Buffer.BlockCopy(arr, 0, out, 0, n * 4)
        return out, n * 4
    import array
    a = array.array(kind, values)
    if a.itemsize != 4:  # paranoia for exotic platforms
        a = array.array("L" if kind == "I" else "f", values)
    import sys
    if sys.byteorder != "little":
        a.byteswap()
    data = a.tobytes() if hasattr(a, "tobytes") else a.tostring()
    return data, n * 4


def _text_bytes(s):
    if _NET:
        return Encoding.UTF8.GetBytes(s)
    return s.encode("utf-8")


def write_glb(path, groups, materials, extras=None, generator="DQT Tools"):
    """Write a .glb file.

    groups    : list of dicts, one per node:
                {"name": str,
                 "prims": [{"pos": [x,y,z,...], "idx": [i,...], "mat": int}, ...]}
                Coordinates are metres, glTF axes (Y up, -Z = north).
    materials : list of dicts {"name": str, "rgba": (r, g, b, a)} with sRGB 0..1.
    extras    : dict stored in asset.extras.
    Returns (vertex_count, triangle_count).
    """
    gl = {
        "asset": {"version": "2.0", "generator": generator},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Model", "children": []}],
        "meshes": [],
        "materials": [],
        "accessors": [],
        "bufferViews": [],
        "buffers": [],
    }
    if extras:
        gl["asset"]["extras"] = extras

    for m in materials:
        r, g, b, a = m["rgba"]
        mat = {
            "name": m["name"],
            "pbrMetallicRoughness": {
                "baseColorFactor": [_srgb_to_linear(r), _srgb_to_linear(g),
                                    _srgb_to_linear(b), max(0.05, min(1.0, float(a)))],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.9,
            },
            "doubleSided": True,
        }
        if a < 0.999:
            mat["alphaMode"] = "BLEND"
        gl["materials"].append(mat)

    blobs = []
    offset = 0
    n_vert = 0
    n_tri = 0

    def add_view(payload, length, target):
        global_offset = offset
        gl["bufferViews"].append({"buffer": 0, "byteOffset": global_offset,
                                  "byteLength": length, "target": target})
        blobs.append(payload)
        return len(gl["bufferViews"]) - 1

    for grp in groups:
        prims = []
        for p in grp["prims"]:
            pos, idx = p["pos"], p["idx"]
            if not pos or not idx:
                continue
            nv = len(pos) // 3
            xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
            data, ln = _pack(pos, "f")
            bv = add_view(data, ln, ARRAY_BUFFER)
            offset += ln
            gl["accessors"].append({"bufferView": bv, "componentType": FLOAT, "count": nv,
                                    "type": "VEC3",
                                    "min": [min(xs), min(ys), min(zs)],
                                    "max": [max(xs), max(ys), max(zs)]})
            a_pos = len(gl["accessors"]) - 1
            data, ln = _pack(idx, "I")
            bv = add_view(data, ln, ELEMENT_ARRAY_BUFFER)
            offset += ln
            gl["accessors"].append({"bufferView": bv, "componentType": UINT,
                                    "count": len(idx), "type": "SCALAR"})
            a_idx = len(gl["accessors"]) - 1
            prims.append({"attributes": {"POSITION": a_pos}, "indices": a_idx,
                          "material": p["mat"], "mode": 4})
            n_vert += nv
            n_tri += len(idx) // 3
        if not prims:
            continue
        gl["meshes"].append({"name": grp["name"], "primitives": prims})
        gl["nodes"].append({"name": grp["name"], "mesh": len(gl["meshes"]) - 1})
        gl["nodes"][0]["children"].append(len(gl["nodes"]) - 1)

    if not gl["materials"]:
        del gl["materials"]
    gl["buffers"].append({"byteLength": offset})

    js = json.dumps(gl, separators=(",", ":"))
    js += " " * ((4 - len(js) % 4) % 4)
    js_bytes = _text_bytes(js)
    js_len = len(js_bytes)
    bin_len = offset  # every view is a multiple of 4 bytes already

    out = _Out(path)
    try:
        out.u32(0x46546C67)  # 'glTF'
        out.u32(2)
        out.u32(12 + 8 + js_len + 8 + bin_len)
        out.u32(js_len)
        out.u32(0x4E4F534A)  # 'JSON'
        out.raw(js_bytes)
        out.u32(bin_len)
        out.u32(0x004E4942)  # 'BIN\0'
        for b in blobs:
            out.raw(b)
    finally:
        out.close()
    return n_vert, n_tri
