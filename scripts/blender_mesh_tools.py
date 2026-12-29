"""
Blender 5.2 + Manifold3D Mesh Processing & Cavity-Safe Surgical Repair Bridge
-----------------------------------------------------------------------------
Combines millisecond in-process manifold3d booleans with safe headless Blender 5.2:
1. surgical-heal (DEFAULT for CAD/containers/threads):
   - Fast-path: in-process manifold3d union for watertight multi-shell STLs/OBJs.
   - Blender 5.2 path: cleans micro-seams, separates shells BEFORE normal recalc,
     runs MANIFOLD boolean with verified EXACT fallback (NEVER silently deletes shells!).
2. remesh (ONLY for solid organic sculptures / raw AI meshes):
   Voxel remesh + automatic <=250k face decimation guard + optional planar bed cut.
3. bed-cut:
   Non-destructive planar bottom cut + Z=0 grounding (manifold3d fast-path + Blender EXACT fallback).
4. hollow-shell:
   True uniform wall thickness via Blender SOLIDIFY (even offset, accurate on 90-deg edges!)
   + optional bottom drain hole placed at actual base-contact centroid.
5. decimate:
   Reduces triangle count while preserving silhouette.

Security: Passes all paths & parameters as JSON via CLI argv after '--' (zero f-string code injection!).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

BLENDER_EXE = os.getenv("BLENDER_EXE", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")
SUPPORTED_OUT_EXTS = (".stl", ".obj")


def _validate_output_ext(output_mesh: str) -> str:
    ext = Path(output_mesh).suffix.lower()
    if ext not in SUPPORTED_OUT_EXTS:
        raise ValueError(
            f"Unsupported output extension '{ext}' for '{output_mesh}'. Supported: {', '.join(SUPPORTED_OUT_EXTS)}"
        )
    return ext


def run_blender_script(python_script_str: str, extra_args: list[str] | None = None) -> str:
    """Run a static Python script inside headless Blender 5.2 with UTF-8 decoding and safe argv passing."""
    if not os.path.isfile(BLENDER_EXE):
        raise FileNotFoundError(f"Blender executable not found at {BLENDER_EXE}")

    cmd = [BLENDER_EXE, "--background", "--python-exit-code", "1", "--python-expr", python_script_str]
    if extra_args:
        cmd.extend(["--"] + [str(a) for a in extra_args])

    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        print(f"[!] Blender error:\n{result.stderr}", file=sys.stderr)
        raise RuntimeError(f"Blender failed with code {result.returncode}: {result.stderr.strip()[:400]}")
    return result.stdout


BLENDER_TOOL_SCRIPT = r"""
import bpy
import bmesh
import json
import os
import sys

payload = json.loads(sys.argv[sys.argv.index("--") + 1])
op = payload["op"]
in_path = payload["input"]
out_path = payload["output"]
in_ext = os.path.splitext(in_path)[1].lower()
out_ext = os.path.splitext(out_path)[1].lower()

bpy.ops.wm.read_factory_settings(use_empty=True)

if in_ext == ".stl":
    bpy.ops.wm.stl_import(filepath=in_path)
elif in_ext == ".obj":
    bpy.ops.wm.obj_import(filepath=in_path)
elif in_ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=in_path)
elif in_ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=in_path)
else:
    raise ValueError("Unsupported input mesh extension: " + in_ext)

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH']
if not mesh_objs:
    raise RuntimeError("No mesh objects imported from " + in_path)


def clean_bmesh(o, merge_dist=0.0005, fill_holes=True):
    bm = bmesh.new()
    bm.from_mesh(o.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=merge_dist)
    bmesh.ops.dissolve_degenerate(bm, dist=0.0001, edges=bm.edges)
    if fill_holes:
        b_edges = [e for e in bm.edges if e.is_boundary]
        if b_edges:
            bmesh.ops.holes_fill(bm, edges=b_edges, sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(o.data)
    bm.free()


def bbox_bounds(o):
    pts = [o.matrix_world @ v.co for v in o.data.vertices]
    if not pts:
        return None
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    zs = [p.z for p in pts]
    return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))


def safe_boolean(target_obj, tool_obj, operation="UNION"):
    # Runs MANIFOLD boolean with verified EXACT fallback; raises rather than silently dropping geometry.
    before_polys = len(target_obj.data.polygons)
    before_bb = bbox_bounds(target_obj)
    tool_bb = bbox_bounds(tool_obj)
    backup = target_obj.data.copy()

    def _union_merged_ok():
        if len(target_obj.data.polygons) == 0:
            return False
        after_bb = bbox_bounds(target_obj)
        if not after_bb or not tool_bb:
            return False
        if operation == "UNION":
            # Verify union bbox actually encompasses tool_obj (catches Blender MANIFOLD silent no-op!)
            tol = 0.05
            return (
                after_bb[0] <= tool_bb[0] + tol and after_bb[1] >= tool_bb[1] - tol
                and after_bb[2] <= tool_bb[2] + tol and after_bb[3] >= tool_bb[3] - tol
                and after_bb[4] <= tool_bb[4] + tol and after_bb[5] >= tool_bb[5] - tol
            )
        return True

    for solver in ("MANIFOLD", "EXACT"):
        bpy.ops.object.select_all(action='DESELECT')
        target_obj.select_set(True)
        bpy.context.view_layer.objects.active = target_obj
        mod = target_obj.modifiers.new(name=f"SafeBool_{solver}", type='BOOLEAN')
        mod.operation = operation
        mod.object = tool_obj
        mod.solver = solver
        bpy.ops.object.modifier_apply(modifier=mod.name)

        if _union_merged_ok():
            bpy.data.meshes.remove(backup)
            return solver
        # Restore backup before trying fallback solver
        old = target_obj.data
        target_obj.data = backup.copy()
        bpy.data.meshes.remove(old)

    bpy.data.meshes.remove(backup)
    raise RuntimeError(
        f"Boolean {operation} failed under both MANIFOLD and EXACT solvers "
        f"(before_polys={before_polys}) -- refusing to silently delete geometry!"
    )


def strip_micro_islands(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.separate(type='LOOSE')
    bpy.ops.object.mode_set(mode='OBJECT')
    parts = [o for o in bpy.data.objects if o.type == 'MESH']
    if len(parts) <= 1:
        return parts[0]
    areas = [(o, sum(p.area for p in o.data.polygons)) for o in parts]
    max_a = max(a for _, a in areas)
    kept = []
    for o, a in areas:
        if a < min(1.5, max_a * 0.002):
            bpy.data.objects.remove(o, do_unlink=True)
        else:
            kept.append(o)
    if not kept:
        kept = [parts[0]]
    bpy.ops.object.select_all(action='DESELECT')
    for o in kept:
        o.select_set(True)
    bpy.context.view_layer.objects.active = kept[0]
    if len(kept) > 1:
        bpy.ops.object.join()
    return bpy.context.active_object


if op == "surgical-heal":
    merge_dist = float(payload.get("merge_dist", 0.0005))
    # Separate loose shells FIRST before normal recalc so internal cavities aren't flipped outward!
    bpy.ops.object.select_all(action='DESELECT')
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]
    if len(mesh_objs) > 1:
        bpy.ops.object.join()
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.separate(type='LOOSE')
    bpy.ops.object.mode_set(mode='OBJECT')
    mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH']

    for o in mesh_objs:
        clean_bmesh(o, merge_dist=merge_dist, fill_holes=True)

    if len(mesh_objs) > 1:
        areas = [(o, sum(p.area for p in o.data.polygons)) for o in mesh_objs]
        max_a = max(a for _, a in areas)
        valid_objs = []
        for o, a in areas:
            if a < min(1.5, max_a * 0.002):
                bpy.data.objects.remove(o, do_unlink=True)
            else:
                valid_objs.append(o)
        mesh_objs = valid_objs

    obj = mesh_objs[0]
    for extra in mesh_objs[1:]:
        safe_boolean(obj, extra, operation="UNION")
        bpy.data.objects.remove(extra, do_unlink=True)
    clean_bmesh(obj, merge_dist=merge_dist, fill_holes=True)

elif op == "remesh":
    voxel_size = float(payload.get("voxel_size", 0.25))
    bed_cut = float(payload.get("bed_cut_mm", 0.0))
    max_faces = int(payload.get("max_faces", 250000))
    bpy.ops.object.select_all(action='DESELECT')
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]
    if len(mesh_objs) > 1:
        bpy.ops.object.join()
    obj = bpy.context.active_object
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    mod = obj.modifiers.new(name="VoxelRemesh", type='REMESH')
    mod.mode = 'VOXEL'
    mod.voxel_size = voxel_size
    bpy.ops.object.modifier_apply(modifier=mod.name)

    poly_cnt = len(obj.data.polygons)
    if poly_cnt > max_faces:
        dec = obj.modifiers.new(name="PolyCap", type='DECIMATE')
        dec.ratio = max(0.05, min(0.95, float(max_faces) / float(poly_cnt)))
        bpy.ops.object.modifier_apply(modifier=dec.name)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if bed_cut > 0:
        z_min_curr = min(v.co.z for v in bm.verts)
        bmesh.ops.bisect_plane(
            bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            plane_co=(0, 0, z_min_curr + bed_cut), plane_no=(0, 0, 1), clear_inner=True
        )
        b_edges = [e for e in bm.edges if e.is_boundary]
        if b_edges:
            bmesh.ops.holes_fill(bm, edges=b_edges)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()

elif op == "bed-cut":
    bed_cut = float(payload.get("bed_cut_mm", 0.40))
    bpy.ops.object.select_all(action='DESELECT')
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]
    if len(mesh_objs) > 1:
        bpy.ops.object.join()
    obj = bpy.context.active_object
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    clean_bmesh(obj)

    if bed_cut > 0:
        bb = bbox_bounds(obj)
        if not bb:
            raise RuntimeError("Empty mesh before bed-cut")
        min_x, max_x, min_y, max_y, min_z, max_z = bb
        cut_z = min_z + bed_cut
        sx = max(max_x - min_x, 10.0) * 2.0 + 20.0
        sy = max(max_y - min_y, 10.0) * 2.0 + 20.0
        sz = max(max_z - min_z, 10.0) + 20.0
        cx, cy = (min_x + max_x) / 2.0, (min_y + max_y) / 2.0

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(cx, cy, cut_z - sz / 2.0))
        cutter = bpy.context.active_object
        cutter.scale = (sx, sy, sz)
        bpy.ops.object.transform_apply(scale=True)

        safe_boolean(obj, cutter, operation="DIFFERENCE")
        bpy.data.objects.remove(cutter, do_unlink=True)
        obj = strip_micro_islands(obj)
        clean_bmesh(obj)

elif op == "hollow-shell":
    wall_mm = float(payload.get("wall_mm", 2.4))
    drain_r = float(payload.get("drain_hole_radius_mm", 4.0))
    bpy.ops.object.select_all(action='DESELECT')
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]
    if len(mesh_objs) > 1:
        bpy.ops.object.join()
    obj = bpy.context.active_object
    clean_bmesh(obj)

    bb = bbox_bounds(obj)
    cx, cy, z_min = (bb[0] + bb[1]) / 2.0, (bb[2] + bb[3]) / 2.0, bb[4]
    obj.location = (-cx, -cy, -z_min)
    bpy.ops.object.transform_apply(location=True)

    # Compute actual base-contact centroid for drain hole (instead of hardcoded (0, 0)!)
    low_verts = [v.co for v in obj.data.vertices if v.co.z <= 0.5]
    if low_verts:
        drain_x = sum(v.x for v in low_verts) / len(low_verts)
        drain_y = sum(v.y for v in low_verts) / len(low_verts)
    else:
        drain_x, drain_y = 0.0, 0.0

    # Use Blender SOLIDIFY with even thickness (accurate wall_mm even on 90-degree corners!)
    mod_s = obj.modifiers.new(name="EvenHollow", type='SOLIDIFY')
    mod_s.solidify_mode = 'NON_MANIFOLD'
    mod_s.thickness = wall_mm
    mod_s.offset = -1.0
    mod_s.use_even_offset = True
    bpy.ops.object.modifier_apply(modifier=mod_s.name)
    clean_bmesh(obj, fill_holes=False)

    if drain_r > 0:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=64, radius=drain_r, depth=wall_mm * 3.0 + 2.0,
            location=(drain_x, drain_y, wall_mm * 0.5)
        )
        cutter = bpy.context.active_object
        safe_boolean(obj, cutter, operation="DIFFERENCE")
        bpy.data.objects.remove(cutter, do_unlink=True)
        clean_bmesh(obj, fill_holes=False)

elif op == "decimate":
    ratio = float(payload.get("ratio", 0.5))
    obj = mesh_objs[0]
    if len(mesh_objs) > 1:
        bpy.ops.object.select_all(action='DESELECT')
        for o in mesh_objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.join()
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new(name="Decimate", type='DECIMATE')
    mod.ratio = ratio
    bpy.ops.object.modifier_apply(modifier=mod.name)
else:
    raise ValueError("Unknown operation: " + op)

if len(obj.data.polygons) == 0:
    raise RuntimeError(f"Operation '{op}' produced an empty mesh (0 faces)!")

if payload.get("ground_z0", True):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bb = bbox_bounds(obj)
    if bb:
        obj.location.x -= (bb[0] + bb[1]) / 2.0
        obj.location.y -= (bb[2] + bb[3]) / 2.0
        obj.location.z -= bb[4]
        bpy.ops.object.transform_apply(location=True)

bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
bpy.context.view_layer.objects.active = obj
os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
if out_ext == ".stl":
    bpy.ops.wm.stl_export(filepath=out_path)
elif out_ext == ".obj":
    bpy.ops.wm.obj_export(filepath=out_path)
else:
    raise ValueError("Unsupported export format: " + out_ext)
print(f"[+] Exported ({len(obj.data.polygons)} faces) -> {out_path}")
"""


def _try_manifold3d_surgical_heal(input_mesh: str, output_mesh: str, ground_z0: bool = True) -> str | None:
    """Fast-path in-process manifold3d boolean union for watertight multi-shell STL/OBJ meshes (~20 ms)."""
    in_ext = Path(input_mesh).suffix.lower()
    if in_ext not in (".stl", ".obj"):
        return None
    try:
        import trimesh

        mesh = trimesh.load(input_mesh, force="mesh")
        shells = mesh.split(only_watertight=False)
        if not shells or not all(s.is_watertight and s.volume > 0.05 for s in shells):
            return None
        if len(shells) > 1:
            max_a = max(float(s.area) for s in shells)
            shells = [s for s in shells if float(s.area) >= min(1.5, max_a * 0.002)]
        res = shells[0] if len(shells) == 1 else trimesh.boolean.union(shells, engine="manifold")
        if res is None or not res.is_watertight or len(res.faces) == 0:
            return None
        if ground_z0:
            b = res.bounds
            res.apply_translation([-(b[0][0] + b[1][0]) * 0.5, -(b[0][1] + b[1][1]) * 0.5, -b[0][2]])
        out_p = Path(output_mesh).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        res.export(str(out_p))
        return f"[+] Exported via manifold3d fast-path ({len(res.faces)} faces) -> {out_p}"
    except Exception:
        return None


def _try_manifold3d_bed_cut(input_mesh: str, output_mesh: str, bed_cut_mm: float, ground_z0: bool = True) -> str | None:
    """Fast-path in-process manifold3d planar bed cut for watertight STL/OBJ meshes."""
    in_ext = Path(input_mesh).suffix.lower()
    if in_ext not in (".stl", ".obj"):
        return None
    try:
        import trimesh

        mesh = trimesh.load(input_mesh, force="mesh")
        if not mesh.is_watertight or mesh.volume <= 0.0:
            return None
        if bed_cut_mm > 0:
            b = mesh.bounds
            ext = mesh.extents
            cut_z = float(b[0][2]) + float(bed_cut_mm)
            sx, sy, sz = max(ext[0], 10.0) * 2.0 + 20.0, max(ext[1], 10.0) * 2.0 + 20.0, max(ext[2], 10.0) + 20.0
            cx, cy = (b[0][0] + b[1][0]) * 0.5, (b[0][1] + b[1][1]) * 0.5
            cutter = trimesh.creation.box(extents=[sx, sy, sz])
            cutter.apply_translation([cx, cy, cut_z - sz * 0.5])
            mesh = trimesh.boolean.difference([mesh, cutter], engine="manifold")
            if mesh is None or not mesh.is_watertight or len(mesh.faces) == 0:
                return None
        if ground_z0:
            b = mesh.bounds
            mesh.apply_translation([-(b[0][0] + b[1][0]) * 0.5, -(b[0][1] + b[1][1]) * 0.5, -b[0][2]])
        out_p = Path(output_mesh).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        mesh.export(str(out_p))
        return f"[+] Exported bed-cut via manifold3d fast-path ({len(mesh.faces)} faces) -> {out_p}"
    except Exception:
        return None


def surgical_heal(
    input_mesh: str,
    output_mesh: str,
    merge_dist: float = 0.0005,
    ground_z0: bool = True,
    backend: str = "auto",
) -> str:
    """Cavity-safe surgical healing (manifold3d fast-path for watertight multi-shells, Blender 5.2 MANIFOLD->EXACT otherwise)."""
    _validate_output_ext(output_mesh)
    in_p = str(Path(input_mesh).resolve())
    out_p = str(Path(output_mesh).resolve())
    if backend in ("auto", "manifold"):
        fast = _try_manifold3d_surgical_heal(in_p, out_p, ground_z0=ground_z0)
        if fast is not None:
            return fast
        if backend == "manifold":
            raise RuntimeError("manifold3d fast-path requires watertight positive-volume STL/OBJ shells; use --backend auto or blender.")
    payload = json.dumps({"op": "surgical-heal", "input": in_p, "output": out_p, "merge_dist": merge_dist, "ground_z0": ground_z0})
    return run_blender_script(BLENDER_TOOL_SCRIPT, extra_args=[payload])


def repair_and_remesh(
    input_mesh: str,
    output_mesh: str,
    voxel_size: float = 0.25,
    bed_cut_mm: float = 0.0,
    max_faces: int = 250000,
) -> str:
    """Voxel Remesh strictly for solid organic / sculpted / raw AI meshes (NEVER hollow CAD/threads)."""
    _validate_output_ext(output_mesh)
    payload = json.dumps({
        "op": "remesh",
        "input": str(Path(input_mesh).resolve()),
        "output": str(Path(output_mesh).resolve()),
        "voxel_size": float(voxel_size),
        "bed_cut_mm": float(bed_cut_mm),
        "max_faces": int(max_faces),
        "ground_z0": True,
    })
    return run_blender_script(BLENDER_TOOL_SCRIPT, extra_args=[payload])


def planar_bed_cut(
    input_mesh: str,
    output_mesh: str,
    bed_cut_mm: float = 0.40,
    ground_z0: bool = True,
    backend: str = "auto",
) -> str:
    """Non-destructive planar bottom cut + Z=0 grounding (manifold3d fast-path + Blender 5.2 fallback)."""
    _validate_output_ext(output_mesh)
    in_p = str(Path(input_mesh).resolve())
    out_p = str(Path(output_mesh).resolve())
    if backend in ("auto", "manifold"):
        fast = _try_manifold3d_bed_cut(in_p, out_p, bed_cut_mm=bed_cut_mm, ground_z0=ground_z0)
        if fast is not None:
            return fast
        if backend == "manifold":
            raise RuntimeError("manifold3d bed-cut requires watertight input; use --backend auto or blender.")
    payload = json.dumps({
        "op": "bed-cut",
        "input": in_p,
        "output": out_p,
        "bed_cut_mm": float(bed_cut_mm),
        "ground_z0": ground_z0,
    })
    return run_blender_script(BLENDER_TOOL_SCRIPT, extra_args=[payload])


def create_hollow_shell(
    input_mesh: str,
    output_mesh: str,
    wall_mm: float = 2.4,
    drain_hole_radius_mm: float = 4.0,
) -> str:
    """Converts a solid sculpture into a uniform-wall hollow shell (Blender SOLIDIFY even-offset) with base-centered drain."""
    _validate_output_ext(output_mesh)
    payload = json.dumps({
        "op": "hollow-shell",
        "input": str(Path(input_mesh).resolve()),
        "output": str(Path(output_mesh).resolve()),
        "wall_mm": float(wall_mm),
        "drain_hole_radius_mm": float(drain_hole_radius_mm),
        "ground_z0": True,
    })
    return run_blender_script(BLENDER_TOOL_SCRIPT, extra_args=[payload])


def decimate_mesh(input_mesh: str, output_mesh: str, ratio: float = 0.5) -> str:
    """Reduce polygon count while preserving geometry."""
    _validate_output_ext(output_mesh)
    payload = json.dumps({
        "op": "decimate",
        "input": str(Path(input_mesh).resolve()),
        "output": str(Path(output_mesh).resolve()),
        "ratio": float(ratio),
        "ground_z0": False,
    })
    return run_blender_script(BLENDER_TOOL_SCRIPT, extra_args=[payload])


def solid_extract_mesh(
    input_mesh: str,
    output_mesh: str,
    target_height_mm: float | None = None,
    pitch_mm: float | None = None,
    bed_cut_mm: float = 0.40,
    max_faces: int = 245000,
    ground_z0: bool = True,
    keep_multi_components: bool = False,
) -> dict:
    """
    2D+3D horizontal-slice flood-fill solid manifold extractor + Marching Cubes.
    Strictly for stubborn raw/pinholed AI meshes (NEVER use on hollow CAD containers or screw threads!).
    Closes collar/base pinholes without voxel bloating, grounds at Z=0, and caps <= 245k faces.
    """
    _validate_output_ext(output_mesh)
    import numpy as np
    import trimesh
    from scipy import ndimage
    from skimage.measure import marching_cubes

    in_p = Path(input_mesh).resolve()
    out_p = Path(output_mesh).resolve()
    if not in_p.exists():
        raise FileNotFoundError(f"Input mesh not found: {in_p}")

    loaded = trimesh.load(str(in_p), force="scene")
    m = loaded.to_geometry() if isinstance(loaded, trimesh.Scene) else loaded
    if m is None or len(m.faces) == 0:
        raise RuntimeError(f"Empty mesh loaded from {in_p}")

    verts = m.vertices.astype(np.float64).copy()
    z_min, z_max = float(verts[:, 2].min()), float(verts[:, 2].max())
    cur_h = max(1e-6, z_max - z_min)
    if target_height_mm is not None and target_height_mm > 0:
        scale = float(target_height_mm) / cur_h
        if ground_z0:
            verts[:, 2] -= z_min
            verts *= scale
        else:
            center = 0.5 * (verts.min(axis=0) + verts.max(axis=0))
            verts = (verts - center) * scale + center
        eff_h = float(target_height_mm)
    else:
        eff_h = cur_h

    m_scaled = trimesh.Trimesh(vertices=verts, faces=m.faces, process=False)
    max_ext = float(m_scaled.extents.max())
    if pitch_mm is None or pitch_mm <= 0:
        use_pitch = max_ext / 240.0
    else:
        use_pitch = float(pitch_mm)
        if max_ext / use_pitch > 400.0:
            use_pitch = max_ext / 400.0
        elif max_ext / use_pitch < 48.0:
            use_pitch = max_ext / 96.0

    rng_state = np.random.get_state()
    np.random.seed(42)
    try:
        pts_surf, _ = trimesh.sample.sample_surface(m_scaled, count=900000)
    finally:
        np.random.set_state(rng_state)
    pts_all = np.vstack([verts, pts_surf])

    pad = 12
    bmin = pts_all.min(axis=0) - pad * use_pitch
    bmax = pts_all.max(axis=0) + pad * use_pitch
    shape = np.ceil((bmax - bmin) / use_pitch).astype(int) + 1
    ijk = np.clip(np.round((pts_all - bmin) / use_pitch).astype(int), pad - 2, shape - (pad - 1))

    occ = np.zeros(tuple(shape), dtype=bool)
    occ[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True

    struct26 = ndimage.generate_binary_structure(3, 3)
    struct6 = ndimage.generate_binary_structure(3, 1)
    bbox_vol = float(np.prod(np.maximum(m_scaled.extents, 1e-6)))
    shell_vol = float(occ.sum()) * (use_pitch ** 3)
    min_solid_vol = max(bbox_vol * 0.14, shell_vol * 2.2, (use_pitch ** 3) * 400.0)

    solid = None
    best_vol = 0.0
    for n_iter in (1, 2, 3, 4, 6, 8):
        st = struct26 if n_iter <= 2 else struct6
        closed = ndimage.binary_dilation(occ, structure=st, iterations=n_iter)
        filled = closed.copy()
        # Per-slice 2D fill along all 3 axes (X, Y, Z) eliminates both vertical pinholes and horizontal air-slits!
        for xi in range(filled.shape[0]):
            sl = filled[xi, :, :]
            if sl.any():
                filled[xi, :, :] = ndimage.binary_fill_holes(sl)
        for yi in range(filled.shape[1]):
            sl = filled[:, yi, :]
            if sl.any():
                filled[:, yi, :] = ndimage.binary_fill_holes(sl)
        for zi in range(filled.shape[2]):
            sl = filled[:, :, zi]
            if sl.any():
                filled[:, :, zi] = ndimage.binary_fill_holes(sl)
        filled = ndimage.binary_fill_holes(filled)

        lbl, n_lbl = ndimage.label(filled)
        if n_lbl > 1:
            sizes = np.bincount(lbl.ravel())
            sizes[0] = 0
            max_sz = int(sizes.max())
            if keep_multi_components:
                keep_ids = np.where(sizes >= max(1, int(max_sz * 0.01)))[0]
                filled = np.isin(lbl, keep_ids)
            else:
                filled = lbl == int(np.argmax(sizes))

        eroded = ndimage.binary_erosion(filled, structure=st, iterations=n_iter)
        eroded = ndimage.binary_fill_holes(eroded)
        if not eroded.any():
            cand = filled
        else:
            lbl2, n_lbl2 = ndimage.label(eroded)
            if n_lbl2 > 1:
                sizes2 = np.bincount(lbl2.ravel())
                sizes2[0] = 0
                max_sz2 = int(sizes2.max())
                if keep_multi_components:
                    keep_ids2 = np.where(sizes2 >= max(1, int(max_sz2 * 0.01)))[0]
                    cand = np.isin(lbl2, keep_ids2)
                else:
                    cand = lbl2 == int(np.argmax(sizes2))
            else:
                cand = eroded

        z_idx = np.where(cand.any(axis=(0, 1)))[0]
        h_est = (z_idx[-1] - z_idx[0]) * use_pitch if len(z_idx) > 1 else 0.0
        vol_est = float(cand.sum()) * (use_pitch ** 3)
        # Plateau check: once above min_solid_vol, stop at the sharpest (smallest n_iter)
        # solid as soon as the next iteration yields <5% additional interior fill!
        if solid is not None and best_vol >= min_solid_vol and vol_est <= best_vol * 1.05:
            break
        if vol_est > best_vol:
            best_vol = vol_est
            solid = cand

    if solid is None or not solid.any():
        raise RuntimeError(f"solid_extract_mesh produced empty volume for {in_p}")

    vol_f = ndimage.gaussian_filter(solid.astype(np.float32), sigma=1.05)
    mc_v, mc_f, _, _ = marching_cubes(vol_f, level=0.5, spacing=(use_pitch, use_pitch, use_pitch))
    mc_v = mc_v + bmin[None, :]

    out_m = trimesh.Trimesh(vertices=mc_v, faces=mc_f, process=True)
    if out_m.volume < 0:
        out_m.invert()
    comps = out_m.split(only_watertight=False)
    if len(comps) > 1:
        comps.sort(key=lambda c: len(c.faces), reverse=True)
        if keep_multi_components:
            min_f = max(20, int(len(comps[0].faces) * 0.01))
            kept = []
            for c in comps:
                if len(c.faces) >= min_f:
                    if c.volume < 0:
                        c.invert()
                    kept.append(c)
            out_m = trimesh.util.concatenate(kept) if kept else comps[0]
        else:
            out_m = comps[0]

    if ground_z0:
        b0, b1 = out_m.bounds
        out_m.apply_translation([-(b0[0] + b1[0]) * 0.5, -(b0[1] + b1[1]) * 0.5, -b0[2]])

    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_raw = out_p.with_name(f"{out_p.stem}._solid_{os.getpid()}_tmp{out_p.suffix}")
    out_m.export(str(tmp_raw))
    try:
        cur_faces = len(out_m.faces)
        if cur_faces > max_faces:
            decimate_mesh(str(tmp_raw), str(tmp_raw), ratio=max(0.05, float(max_faces) / float(cur_faces)))
        if bed_cut_mm > 0:
            planar_bed_cut(str(tmp_raw), str(out_p), bed_cut_mm=bed_cut_mm, ground_z0=ground_z0)
        else:
            os.replace(tmp_raw, out_p)
    finally:
        tmp_raw.unlink(missing_ok=True)

    final_m = trimesh.load(str(out_p), force="mesh")
    return {
        "output": str(out_p),
        "faces": int(len(final_m.faces)),
        "watertight": bool(final_m.is_watertight),
        "volume_mm3": round(float(final_m.volume), 2),
        "pitch_mm": round(use_pitch, 4),
        "extents_mm": [round(float(x), 2) for x in final_m.extents],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Blender 5.2 + Manifold3D Mesh Processing & Cavity-Safe Healing Bridge")
    parser.add_argument("command", choices=["surgical-heal", "remesh", "bed-cut", "hollow-shell", "decimate", "solid-extract", "check"])
    parser.add_argument("input_pos", nargs="?", default=None, help="Optional positional input mesh path")
    parser.add_argument("output_pos", nargs="?", default=None, help="Optional positional output mesh path")
    parser.add_argument("--input", dest="input_opt", default=None, help="Input mesh file (.stl, .obj, .glb)")
    parser.add_argument("--output", dest="output_opt", default=None, help="Output mesh file (.stl, .obj)")
    parser.add_argument("--backend", choices=["auto", "manifold", "blender"], default="auto")
    parser.add_argument("--voxel", type=float, default=None, help="Voxel size in mm (default: 0.25 for remesh, auto for solid-extract)")
    parser.add_argument("--bed-cut", type=float, default=None, help="Planar bottom cut in mm (default: 0.40 for bed-cut, 0.0 for remesh)")
    parser.add_argument("--wall", type=float, default=2.4, help="Wall thickness in mm for hollow-shell mode")
    parser.add_argument("--drain-radius", type=float, default=4.0, help="Bottom drain/vent radius in mm (0 to disable)")
    parser.add_argument("--ratio", type=float, default=0.5, help="Decimation ratio (0.05 - 0.95)")
    parser.add_argument("--height-mm", type=float, default=None, help="Optional target Z height in mm for solid-extract")
    args = parser.parse_args()

    if args.command == "check":
        print(f"Blender Path: {BLENDER_EXE}")
        print(f"Exists: {os.path.isfile(BLENDER_EXE)}")
        out = run_blender_script("import bpy; print('Blender Version:', bpy.app.version_string)")
        print(out)
        return

    in_file = args.input_opt or args.input_pos
    out_file = args.output_opt or args.output_pos
    if not in_file:
        parser.error("Input mesh path is required (pass positional <input> or --input <path>)")

    stem, ext = os.path.splitext(in_file)
    out_ext = ext if ext.lower() in SUPPORTED_OUT_EXTS else ".stl"

    if args.command == "surgical-heal":
        output = out_file or f"{stem}_healed{out_ext}"
        print(surgical_heal(in_file, output, backend=args.backend))
    elif args.command == "remesh":
        output = out_file or f"{stem}_remeshed{out_ext}"
        bc = 0.0 if args.bed_cut is None else args.bed_cut
        vx = 0.25 if args.voxel is None else args.voxel
        print(repair_and_remesh(in_file, output, voxel_size=vx, bed_cut_mm=bc))
    elif args.command == "bed-cut":
        output = out_file or f"{stem}_bedcut{out_ext}"
        bc = 0.40 if args.bed_cut is None else args.bed_cut
        print(planar_bed_cut(in_file, output, bed_cut_mm=bc, backend=args.backend))
    elif args.command == "hollow-shell":
        output = out_file or f"{stem}_hollow{out_ext}"
        print(create_hollow_shell(in_file, output, wall_mm=args.wall, drain_hole_radius_mm=args.drain_radius))
    elif args.command == "decimate":
        output = out_file or f"{stem}_decimated{out_ext}"
        print(decimate_mesh(in_file, output, ratio=args.ratio))
    elif args.command == "solid-extract":
        output = out_file or f"{stem}_solid{out_ext}"
        bc = 0.40 if args.bed_cut is None else args.bed_cut
        print(json.dumps(solid_extract_mesh(in_file, output, target_height_mm=args.height_mm, pitch_mm=args.voxel, bed_cut_mm=bc), indent=2))


if __name__ == "__main__":
    main()
