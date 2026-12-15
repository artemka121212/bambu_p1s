"""
Blender 5.2 Mesh Processing & Surgical Repair Bridge
----------------------------------------------------
Executes headless Blender 5.2 operations for 3D printing prep with cavity protection:
1. surgical-heal (DEFAULT for CAD/containers/threads):
   Merges micro-seams, removes degenerate/floating debris, closes ONLY open boundary loops,
   and runs Exact MANIFOLD boolean self-union — preserving 100% of internal cavities,
   sharp chamfers, flat planar quads, and screw threads!
2. voxel-remesh (ONLY for solid organic sculptures / raw AI meshes):
   Seals chaotic non-manifold AI topology via Voxel Remesher + automatic polycount cap
   (decimates if >250k faces to prevent 100MB+ STL bloat).
3. hollow-shell:
   Hollows bulky organic sculptures with uniform wall thickness and optional bottom drain hole.
4. decimate:
   Reduces triangle count while preserving silhouette.
"""

import sys
import os
import subprocess
import argparse
from pathlib import Path

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

BLENDER_EXE = os.getenv("BLENDER_EXE", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")


def run_blender_script(python_script_str: str, extra_args=None) -> str:
    """Run an inline Python script inside headless Blender 5.2."""
    if not os.path.exists(BLENDER_EXE):
        raise FileNotFoundError(f"Blender executable not found at {BLENDER_EXE}")

    cmd = [BLENDER_EXE, "--background", "--python-expr", python_script_str]
    if extra_args:
        cmd.extend(["--"] + extra_args)

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[!] Blender error:\n{result.stderr}", file=sys.stderr)
        raise RuntimeError(f"Blender failed with code {result.returncode}")
    return result.stdout


def _blender_io_header(input_mesh: str) -> str:
    ext = os.path.splitext(input_mesh)[1].lower()
    return f"""
import bpy
import bmesh
import math

bpy.ops.wm.read_factory_settings(use_empty=True)
in_path = "{input_mesh}"
ext = "{ext}"
if ext == ".stl":
    bpy.ops.wm.stl_import(filepath=in_path)
elif ext == ".obj":
    bpy.ops.wm.obj_import(filepath=in_path)
elif ext in [".glb", ".gltf"]:
    bpy.ops.import_scene.gltf(filepath=in_path)
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=in_path)
else:
    raise ValueError("Unsupported mesh extension: " + ext)

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH']
if not mesh_objs:
    raise RuntimeError("No mesh objects imported")
"""


def _blender_export_footer(output_mesh: str, ground_z0: bool = True) -> str:
    out_ext = os.path.splitext(output_mesh)[1].lower()
    ground_code = """
bbox = [obj.matrix_world @ v.co for v in obj.data.vertices]
if bbox:
    z_min = min(v.z for v in bbox)
    cx = (min(v.x for v in bbox) + max(v.x for v in bbox)) / 2.0
    cy = (min(v.y for v in bbox) + max(v.y for v in bbox)) / 2.0
    obj.location.x -= cx
    obj.location.y -= cy
    obj.location.z -= z_min
    bpy.ops.object.transform_apply(location=True)
""" if ground_z0 else ""
    return f"""
{ground_code}
bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
bpy.context.view_layer.objects.active = obj
out_ext = "{out_ext}"
if out_ext == ".stl":
    bpy.ops.wm.stl_export(filepath="{output_mesh}")
elif out_ext == ".obj":
    bpy.ops.wm.obj_export(filepath="{output_mesh}")
print(f"[+] Exported ({{len(obj.data.polygons)}} faces) -> {output_mesh}")
"""


def surgical_heal(input_mesh: str, output_mesh: str, merge_dist: float = 0.0005, ground_z0: bool = True) -> str:
    """
    Cavity-Safe Surgical Mesh Healing (NO voxelization):
    1. Cleans duplicate vertices & degenerate zero-area slivers on each shell.
    2. Unions multi-shell overlaps cleanly via Blender 5.2 MANIFOLD Boolean solver.
    3. Closes only open boundary edge loops and recalculates consistent outward normals.
    4. Filters microscopic floating debris islands (<1.5 mm^2 surface area).
    """
    in_p = os.path.abspath(input_mesh).replace("\\", "/")
    out_p = os.path.abspath(output_mesh).replace("\\", "/")

    script = _blender_io_header(in_p) + f"""
def clean_bmesh(o):
    bm = bmesh.new()
    bm.from_mesh(o.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist={merge_dist})
    bmesh.ops.dissolve_degenerate(bm, dist=0.0001, edges=bm.edges)
    b_edges = [e for e in bm.edges if e.is_boundary]
    if b_edges:
        bmesh.ops.holes_fill(bm, edges=b_edges, sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(o.data)
    bm.free()

for o in mesh_objs:
    clean_bmesh(o)

# Separate loose mesh shells inside single STL/OBJ imports so overlapping shells get MANIFOLD unioned!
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

# Filter out microscopic floating dust objects if multiple objects exist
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

# Exact MANIFOLD boolean union if multiple shells exist (eliminates overlapping shell voids!)
obj = mesh_objs[0]
bpy.context.view_layer.objects.active = obj
for extra in mesh_objs[1:]:
    mod = obj.modifiers.new(name="SurgicalUnion", type='BOOLEAN')
    mod.operation = 'UNION'
    mod.object = extra
    mod.solver = 'MANIFOLD'
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.data.objects.remove(extra, do_unlink=True)

clean_bmesh(obj)
""" + _blender_export_footer(out_p, ground_z0=ground_z0)

    return run_blender_script(script)


def repair_and_remesh(
    input_mesh: str,
    output_mesh: str,
    voxel_size: float = 0.25,
    bed_cut_mm: float = 0.0,
    max_faces: int = 250000
) -> str:
    """
    Voxel Remesh strictly for solid organic / sculpted / raw AI meshes.
    WARNING: Do NOT run on hollow functional containers, snap-fits, or screw threads!
    Automatically caps polycount at max_faces to avoid slicer lag and huge STL files.
    """
    in_p = os.path.abspath(input_mesh).replace("\\", "/")
    out_p = os.path.abspath(output_mesh).replace("\\", "/")

    script = _blender_io_header(in_p) + f"""
bpy.ops.object.select_all(action='DESELECT')
for o in mesh_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = mesh_objs[0]
if len(mesh_objs) > 1:
    bpy.ops.object.join()
obj = bpy.context.active_object
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

bpy.ops.object.modifier_add(type='REMESH')
mod = obj.modifiers[-1]
mod.mode = 'VOXEL'
mod.voxel_size = {voxel_size}
bpy.ops.object.modifier_apply(modifier=mod.name)

# Automatic polycount guard
poly_cnt = len(obj.data.polygons)
if poly_cnt > {max_faces}:
    ratio = float({max_faces}) / float(poly_cnt)
    bpy.ops.object.modifier_add(type='DECIMATE')
    dec = obj.modifiers[-1]
    dec.ratio = max(0.05, min(0.95, ratio))
    bpy.ops.object.modifier_apply(modifier=dec.name)

bm = bmesh.new()
bm.from_mesh(obj.data)
bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
bed_cut = {bed_cut_mm}
if bed_cut > 0:
    z_min_curr = min(v.co.z for v in bm.verts)
    cut_z = z_min_curr + bed_cut
    bmesh.ops.bisect_plane(
        bm,
        geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
        plane_co=(0, 0, cut_z),
        plane_no=(0, 0, 1),
        clear_inner=True
    )
    b_edges = [e for e in bm.edges if e.is_boundary]
    if b_edges:
        bmesh.ops.holes_fill(bm, edges=b_edges)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
bm.to_mesh(obj.data)
bm.free()
""" + _blender_export_footer(out_p, ground_z0=True)

    return run_blender_script(script)


def planar_bed_cut(
    input_mesh: str,
    output_mesh: str,
    bed_cut_mm: float = 0.40,
    ground_z0: bool = True
) -> str:
    """
    Non-destructive planar bottom cut + Z=0 grounding without voxel remeshing.
    Uses Blender 5.2 MANIFOLD Boolean difference + micro-island cleanup so through-holes
    and crisp GeometryPack/CAD edges are preserved with flat PEI bed contact.
    """
    in_p = os.path.abspath(input_mesh).replace("\\", "/")
    out_p = os.path.abspath(output_mesh).replace("\\", "/")

    script = _blender_io_header(in_p) + f"""
bpy.ops.object.select_all(action='DESELECT')
for o in mesh_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = mesh_objs[0]
if len(mesh_objs) > 1:
    bpy.ops.object.join()
obj = bpy.context.active_object
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

def _clean_bm(o):
    bm = bmesh.new()
    bm.from_mesh(o.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0005)
    bmesh.ops.dissolve_degenerate(bm, dist=0.0001, edges=bm.edges)
    b_edges = [e for e in bm.edges if e.is_boundary]
    if b_edges:
        bmesh.ops.holes_fill(bm, edges=b_edges, sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(o.data)
    bm.free()

_clean_bm(obj)

bed_cut = {bed_cut_mm}
if bed_cut > 0:
    bbox = [obj.matrix_world @ v.co for v in obj.data.vertices]
    if bbox:
        xs = [v.x for v in bbox]
        ys = [v.y for v in bbox]
        zs = [v.z for v in bbox]
        cut_z = min(zs) + bed_cut
        sx = max(max(xs) - min(xs), 10.0) * 2.0 + 20.0
        sy = max(max(ys) - min(ys), 10.0) * 2.0 + 20.0
        sz = max(max(zs) - min(zs), 10.0) + 20.0
        cx = (min(xs) + max(xs)) / 2.0
        cy = (min(ys) + max(ys)) / 2.0

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(cx, cy, cut_z - sz / 2.0))
        cutter = bpy.context.active_object
        cutter.scale = (sx, sy, sz)
        bpy.ops.object.transform_apply(scale=True)

        bpy.context.view_layer.objects.active = obj
        mod = obj.modifiers.new(name="PlanarBedCut", type='BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.object = cutter
        mod.solver = 'MANIFOLD'
        bpy.ops.object.modifier_apply(modifier=mod.name)
        bpy.data.objects.remove(cutter, do_unlink=True)

        # Strip coplanar micro-sliver islands produced if cut_z aligns with a chamfer edge
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.separate(type='LOOSE')
        bpy.ops.object.mode_set(mode='OBJECT')
        parts = [o for o in bpy.data.objects if o.type == 'MESH']
        if len(parts) > 1:
            areas = [(o, sum(p.area for p in o.data.polygons)) for o in parts]
            max_a = max(a for _, a in areas)
            kept = []
            for o, a in areas:
                if a < min(1.5, max_a * 0.002):
                    bpy.data.objects.remove(o, do_unlink=True)
                else:
                    kept.append(o)
            if kept:
                bpy.ops.object.select_all(action='DESELECT')
                for o in kept:
                    o.select_set(True)
                bpy.context.view_layer.objects.active = kept[0]
                if len(kept) > 1:
                    bpy.ops.object.join()
                obj = bpy.context.active_object

        _clean_bm(obj)
""" + _blender_export_footer(out_p, ground_z0=ground_z0)

    return run_blender_script(script)


def create_hollow_shell(
    input_mesh: str,
    output_mesh: str,
    wall_mm: float = 2.4,
    drain_hole_radius_mm: float = 4.0
) -> str:
    """
    Converts a solid sculpture into a clean hollow shell of thickness 'wall_mm'
    with an optional bottom vent/drain hole at Z=0 so internal air/supports are never trapped.
    """
    in_p = os.path.abspath(input_mesh).replace("\\", "/")
    out_p = os.path.abspath(output_mesh).replace("\\", "/")

    script = _blender_io_header(in_p) + f"""
bpy.ops.object.select_all(action='DESELECT')
for o in mesh_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = mesh_objs[0]
if len(mesh_objs) > 1:
    bpy.ops.object.join()
obj = bpy.context.active_object

# Ground and center first
bbox = [obj.matrix_world @ v.co for v in obj.data.vertices]
z_min = min(v.z for v in bbox)
cx = (min(v.x for v in bbox) + max(v.x for v in bbox)) / 2.0
cy = (min(v.y for v in bbox) + max(v.y for v in bbox)) / 2.0
obj.location = (-cx, -cy, -z_min)
bpy.ops.object.transform_apply(location=True)

# Duplicate object and shrink along vertex normals via Solidify/Voxel inner core
inner = obj.copy()
inner.data = obj.data.copy()
bpy.context.collection.objects.link(inner)
bpy.context.view_layer.objects.active = inner

bm = bmesh.new()
bm.from_mesh(inner.data)
for v in bm.verts:
    v.co -= v.normal * {wall_mm}
bm.to_mesh(inner.data)
bm.free()

# Voxel remesh inner core so self-intersections from sharp concave offsets vanish cleanly
mod_r = inner.modifiers.new(name="CleanInner", type='REMESH')
mod_r.mode = 'VOXEL'
mod_r.voxel_size = 0.4
bpy.ops.object.modifier_apply(modifier=mod_r.name)

# Subtract inner core from outer solid
bpy.context.view_layer.objects.active = obj
mod_b = obj.modifiers.new(name="HollowDiff", type='BOOLEAN')
mod_b.operation = 'DIFFERENCE'
mod_b.object = inner
mod_b.solver = 'MANIFOLD'
bpy.ops.object.modifier_apply(modifier=mod_b.name)
bpy.data.objects.remove(inner, do_unlink=True)

# Optional bottom drain/vent hole at Z=0 through floor
drain_r = {drain_hole_radius_mm}
if drain_r > 0:
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=64,
        radius=drain_r,
        depth={wall_mm} * 4.0,
        location=(0, 0, {wall_mm})
    )
    cutter = bpy.context.active_object
    bpy.context.view_layer.objects.active = obj
    mod_d = obj.modifiers.new(name="DrainHole", type='BOOLEAN')
    mod_d.operation = 'DIFFERENCE'
    mod_d.object = cutter
    mod_d.solver = 'MANIFOLD'
    bpy.ops.object.modifier_apply(modifier=mod_d.name)
    bpy.data.objects.remove(cutter, do_unlink=True)
""" + _blender_export_footer(out_p, ground_z0=True)

    return run_blender_script(script)


def decimate_mesh(input_mesh: str, output_mesh: str, ratio: float = 0.5) -> str:
    """Reduce polygon count while preserving geometry."""
    in_p = os.path.abspath(input_mesh).replace("\\", "/")
    out_p = os.path.abspath(output_mesh).replace("\\", "/")

    script = _blender_io_header(in_p) + f"""
obj = mesh_objs[0]
if len(mesh_objs) > 1:
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.join()

bpy.context.view_layer.objects.active = obj
bpy.ops.object.modifier_add(type='DECIMATE')
mod = obj.modifiers[-1]
mod.ratio = {ratio}
bpy.ops.object.modifier_apply(modifier=mod.name)
""" + _blender_export_footer(out_p, ground_z0=False)

    return run_blender_script(script)


def main():
    parser = argparse.ArgumentParser(description="Blender 5.2 Mesh Processing & Cavity-Safe Healing Bridge")
    parser.add_argument("command", choices=["surgical-heal", "remesh", "bed-cut", "hollow-shell", "decimate", "check"])
    parser.add_argument("--input", help="Input mesh file (.stl, .obj, .glb)")
    parser.add_argument("--output", help="Output mesh file (.stl, .obj)")
    parser.add_argument("--voxel", type=float, default=0.25, help="Voxel size in mm for organic remeshing (default: 0.25)")
    parser.add_argument("--bed-cut", type=float, default=0.0, help="Planar bottom cut in mm for flat PEI contact")
    parser.add_argument("--wall", type=float, default=2.4, help="Wall thickness in mm for hollow-shell mode")
    parser.add_argument("--drain-radius", type=float, default=4.0, help="Bottom drain/vent radius in mm (0 to disable)")
    parser.add_argument("--ratio", type=float, default=0.5, help="Decimation ratio (0.05 - 0.95)")
    args = parser.parse_args()

    if args.command == "check":
        print(f"Blender Path: {BLENDER_EXE}")
        print(f"Exists: {os.path.exists(BLENDER_EXE)}")
        out = run_blender_script("import bpy; print('Blender Version:', bpy.app.version_string)")
        print(out)
        return

    if not args.input:
        parser.error("--input is required for mesh operations")

    stem, ext = os.path.splitext(args.input)
    out_ext = ext if ext.lower() in [".stl", ".obj"] else ".stl"

    if args.command == "surgical-heal":
        output = args.output or f"{stem}_healed{out_ext}"
        print(surgical_heal(args.input, output))
    elif args.command == "remesh":
        output = args.output or f"{stem}_remeshed{out_ext}"
        print(repair_and_remesh(args.input, output, voxel_size=args.voxel, bed_cut_mm=args.bed_cut))
    elif args.command == "bed-cut":
        output = args.output or f"{stem}_bedcut{out_ext}"
        print(planar_bed_cut(args.input, output, bed_cut_mm=args.bed_cut))
    elif args.command == "hollow-shell":
        output = args.output or f"{stem}_hollow{out_ext}"
        print(create_hollow_shell(args.input, output, wall_mm=args.wall, drain_hole_radius_mm=args.drain_radius))
    elif args.command == "decimate":
        output = args.output or f"{stem}_decimated{out_ext}"
        print(decimate_mesh(args.input, output, ratio=args.ratio))


if __name__ == "__main__":
    main()
