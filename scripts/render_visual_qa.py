"""
6-View Studio & Cavity QA Renderer (Blender 5.2 Headless)
---------------------------------------------------------
Generates a single 3x2 high-contrast Engineering QA Contact Sheet:
1. PERSPECTIVE (on 256x256mm Textured PEI + 18x28mm Cutter Zone)
2. FRONT ELEVATION
3. SIDE PROFILE
4. BED CONTACT FOOTPRINT (Z=0, aspect-accurate framing with zero edge clipping)
5. AXIAL SECTION CUTAWAY (native Boolean coral cut-plane exposing cavities without recoloring front walls)
6. OVERHANG HEATMAP (under-bed upward angle looking at undersides/ceilings, NumPy-vectorized colors)

Cleans up intermediate single-angle PNGs and temp STLs inside try/finally to enforce Zero Clutter.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

BLENDER_EXE = os.getenv("BLENDER_EXE", r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")


BLENDER_RENDER_SCRIPT = r"""
import bpy
import math
import os
import sys
import numpy as np

args = sys.argv[sys.argv.index("--") + 1:]
model_path = args[0]
out_dir = args[1]
model_name = args[2]
printer_key = args[3] if len(args) > 3 else "p1s"
preserve_bed_coords = (args[4].lower() == "true") if len(args) > 4 else False

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.resolution_x = 800
scene.render.resolution_y = 600
scene.render.image_settings.file_format = 'PNG'


def _ensure_node_tree(id_block):
    if getattr(id_block, "node_tree", None) is None:
        id_block.use_nodes = True
    return id_block.node_tree


world = bpy.data.worlds.new("QAWorld")
w_nt = _ensure_node_tree(world)
bg = w_nt.nodes.get("Background")
if bg:
    bg.inputs['Color'].default_value = (0.045, 0.05, 0.06, 1.0)
scene.world = world

# Import mesh (.stl, .obj, or .glb/.gltf)
ext = os.path.splitext(model_path)[1].lower()
if ext == '.stl':
    bpy.ops.wm.stl_import(filepath=model_path)
elif ext == '.obj':
    bpy.ops.wm.obj_import(filepath=model_path)
elif ext in ('.glb', '.gltf'):
    bpy.ops.import_scene.gltf(filepath=model_path)
else:
    raise ValueError("Unsupported format for Blender QA script: " + ext)

mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH']
if not mesh_objs:
    raise RuntimeError("No mesh objects found in " + model_path)

# Assign distinct matte AMS filament preview colors when multi-part .3mf/.glb has >=2 parts
ams_palette = [
    (0.86, 0.89, 0.93, 1.0),  # Slot 1: Warm Studio Ivory
    (0.20, 0.56, 0.68, 1.0),  # Slot 2: Steel Teal
    (0.85, 0.44, 0.22, 1.0),  # Slot 3: Terracotta Amber
    (0.36, 0.66, 0.42, 1.0),  # Slot 4: Sage Green
    (0.64, 0.42, 0.72, 1.0),  # Slot 5: Muted Plum
    (0.84, 0.72, 0.26, 1.0),  # Slot 6: Ochre Yellow
]
multi_part_colored = len(mesh_objs) > 1
for idx_o, o in enumerate(mesh_objs):
    pmat = bpy.data.materials.new(name=f"AMS_Part_{idx_o + 1}")
    pbsdf = _ensure_node_tree(pmat).nodes.get("Principled BSDF")
    if pbsdf:
        pbsdf.inputs['Base Color'].default_value = ams_palette[idx_o % len(ams_palette)]
        pbsdf.inputs['Roughness'].default_value = 0.34
    o.data.materials.clear()
    o.data.materials.append(pmat)

bpy.ops.object.select_all(action='DESELECT')
for o in mesh_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = mesh_objs[0]
bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
if len(mesh_objs) > 1:
    bpy.ops.object.join()

obj = bpy.context.active_object
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# Materials
mat_body = bpy.data.materials.new(name="PLA_Studio")
bsdf = _ensure_node_tree(mat_body).nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.86, 0.89, 0.93, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.32

mat_cut = bpy.data.materials.new(name="CutSection_Coral")
bsdf_cut = _ensure_node_tree(mat_cut).nodes.get("Principled BSDF")
if bsdf_cut:
    bsdf_cut.inputs['Base Color'].default_value = (0.98, 0.30, 0.14, 1.0)
    bsdf_cut.inputs['Roughness'].default_value = 0.45
    if 'Emission Color' in bsdf_cut.inputs:
        bsdf_cut.inputs['Emission Color'].default_value = (0.98, 0.30, 0.14, 1.0)
        bsdf_cut.inputs['Emission Strength'].default_value = 0.35

mat_heat = bpy.data.materials.new(name="OverhangHeatmap")
nt = _ensure_node_tree(mat_heat)
bsdf_h = nt.nodes.get("Principled BSDF")
vcol_node = nt.nodes.new(type="ShaderNodeVertexColor")
vcol_node.layer_name = "OverhangCol"
nt.links.new(vcol_node.outputs["Color"], bsdf_h.inputs["Base Color"])
bsdf_h.inputs["Roughness"].default_value = 0.45

if not multi_part_colored:
    obj.data.materials.clear()
    obj.data.materials.append(mat_body)

# Compute real input bounding box BEFORE normalization (M09: preserve actual bed placement in Panel 1!)
verts_world = [obj.matrix_world @ v.co for v in obj.data.vertices]
min_x, max_x = min(v.x for v in verts_world), max(v.x for v in verts_world)
min_y, max_y = min(v.y for v in verts_world), max(v.y for v in verts_world)
min_z, max_z = min(v.z for v in verts_world), max(v.z for v in verts_world)

cx = (min_x + max_x) / 2.0
cy = (min_y + max_y) / 2.0
size_x = max_x - min_x
size_y = max_y - min_y
size_z = max_z - min_z
max_dim = max(size_x, size_y, size_z, 24.0)

if preserve_bed_coords:
    # 3MF coordinates live in [0..256] x [0..256] bed space -> shift ONLY by (-128, -128, 0) so bed center is (0,0)
    # while keeping exact XY offset from cutter/aux zones AND exact Z offset (floating parts stay visibly floating!)
    obj.location = (-128.0, -128.0, 0.0)
    bpy.ops.object.transform_apply(location=True)
    p1_cx, p1_cy, p1_z_mid = cx - 128.0, cy - 128.0, (min_z + max_z) * 0.5
else:
    # Standalone STL/STEP: center XY on bed, preserve non-zero min_z so floating models are visible in Panel 1
    obj.location = (-cx, -cy, 0.0)
    bpy.ops.object.transform_apply(location=True)
    p1_cx, p1_cy, p1_z_mid = 0.0, 0.0, (min_z + max_z) * 0.5

# Build Plate: Bambu Textured PEI (256 x 256 mm) + 18x28mm Front-Left Cutter Exclusion Zone
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, -1.0))
bed = bpy.context.active_object
bed.scale = (256.0, 256.0, 2.0)
mat_bed = bpy.data.materials.new("PEI_Bed")
b_bsdf = _ensure_node_tree(mat_bed).nodes.get("Principled BSDF")
if b_bsdf:
    b_bsdf.inputs['Base Color'].default_value = (0.11, 0.12, 0.13, 1.0)
    b_bsdf.inputs['Roughness'].default_value = 0.88
bed.data.materials.append(mat_bed)

if printer_key == "x2d":
    # Bambu Lab X2D: left 0..20.5 mm strip is main-nozzle-only (amber zone)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-128.0 + 10.25, 0.0, 0.05))
    cutter_zone = bpy.context.active_object
    cutter_zone.scale = (20.5, 256.0, 0.15)
    mat_cz = bpy.data.materials.new("X2DAuxStrip")
    cz_bsdf = _ensure_node_tree(mat_cz).nodes.get("Principled BSDF")
    if cz_bsdf:
        cz_bsdf.inputs['Base Color'].default_value = (0.78, 0.45, 0.08, 1.0)
    cutter_zone.data.materials.append(mat_cz)
else:
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-128.0 + 9.0, -128.0 + 14.0, 0.05))
    cutter_zone = bpy.context.active_object
    cutter_zone.scale = (18.0, 28.0, 0.15)
    mat_cz = bpy.data.materials.new("CutterZone")
    cz_bsdf = _ensure_node_tree(mat_cz).nodes.get("Principled BSDF")
    if cz_bsdf:
        cz_bsdf.inputs['Base Color'].default_value = (0.75, 0.12, 0.12, 1.0)
    cutter_zone.data.materials.append(mat_cz)

# Studio Lights
bpy.ops.object.light_add(type='SUN', location=(150, -150, 250))
sun = bpy.context.active_object
sun.data.energy = 3.8
sun.rotation_euler = (math.radians(52), math.radians(12), math.radians(-38))

bpy.ops.object.light_add(type='SUN', location=(-150, -100, 120))
fill = bpy.context.active_object
fill.data.energy = 1.8
fill.rotation_euler = (math.radians(65), math.radians(-20), math.radians(35))

bpy.ops.object.empty_add(type='PLAIN_AXES', location=(0, 0, size_z * 0.45))
target = bpy.context.active_object

bpy.ops.object.camera_add()
cam = bpy.context.active_object
scene.camera = cam
ttc = cam.constraints.new(type='TRACK_TO')
ttc.target = target
ttc.track_axis = 'TRACK_NEGATIVE_Z'
ttc.up_axis = 'UP_Y'


def do_render(filename):
    scene.render.filepath = os.path.join(out_dir, filename)
    bpy.ops.render.render(write_still=True)


dist = max_dim * 2.15

# 1. Perspective (Actual Bed Placement on 256x256 PEI Plate — preserves true XY offset & Z height!)
p1_dist = max(dist, 340.0 if preserve_bed_coords else dist)
target.location = (0.0, 0.0, max(0.0, p1_z_mid * 0.5)) if preserve_bed_coords else (p1_cx, p1_cy, p1_z_mid)
cam.location = (p1_dist * 0.88, -p1_dist * 0.98, max(0.0, p1_z_mid) + p1_dist * 0.68)
do_render(f"{model_name}_v1_persp.png")

# Normalize object to centered Z=0 for close-up inspection views (Panels 2-6)
if preserve_bed_coords:
    obj.location = (-(cx - 128.0), -(cy - 128.0), -min_z)
else:
    obj.location = (0.0, 0.0, -min_z)
bpy.ops.object.transform_apply(location=True)
target.location = (0, 0, size_z * 0.45)

# 2. Front Elevation
cam.location = (0, -dist * 1.35, size_z * 0.48)
do_render(f"{model_name}_v2_front.png")

# 3. Side Profile
cam.location = (dist * 1.35, 0, size_z * 0.48)
do_render(f"{model_name}_v3_side.png")

# 4. Bottom Bed Contact (Z=0) -- aspect-accurate framing (lens=50mm, 36x27mm sensor @ 800x600 => zero clipping!)
bed.hide_render = True
cutter_zone.hide_render = True
target.location = (0, 0, 0)
bpy.ops.object.light_add(type='SUN', location=(0, 0, -150))
bot_sun = bpy.context.active_object
bot_sun.data.energy = 3.0
bot_sun.rotation_euler = (math.radians(180), 0, 0)
ttc.up_axis = 'UP_Y'
bot_dist = max(size_y * 2.25, size_x * 1.70, 54.0)
cam.location = (0, -0.01, -bot_dist)
do_render(f"{model_name}_v4_bottom.png")

# 5. Overhang Heatmap View (vectorized NumPy vertex coloring + TRUE under-bed upward camera angle!)
col_attr = obj.data.color_attributes.new(name="OverhangCol", type='BYTE_COLOR', domain='CORNER')
n_polys = len(obj.data.polygons)
n_loops = len(obj.data.loops)
p_normals = np.empty(n_polys * 3, dtype=np.float32)
p_centers = np.empty(n_polys * 3, dtype=np.float32)
p_loop_tot = np.empty(n_polys, dtype=np.int32)
obj.data.polygons.foreach_get("normal", p_normals)
obj.data.polygons.foreach_get("center", p_centers)
obj.data.polygons.foreach_get("loop_total", p_loop_tot)
nz = p_normals[2::3]
cz = p_centers[2::3]

poly_rgba = np.empty((n_polys, 4), dtype=np.float32)
# Default crimson red (>60 deg steep overhang / ceiling: nz < -sin(60 deg) = -0.866)
poly_rgba[:] = (0.95, 0.12, 0.14, 1.0)
# Caution amber (45..60 deg: -0.866 <= nz < -0.7071)
poly_rgba[nz >= -0.8660] = (0.96, 0.70, 0.10, 1.0)
# Safe emerald green (<=45 deg: nz >= -0.7071)
poly_rgba[nz >= -0.7071] = (0.18, 0.78, 0.38, 1.0)
# Bed contact cyan-blue (z < 0.25 & nz < -0.92)
poly_rgba[(cz < 0.25) & (nz < -0.92)] = (0.15, 0.65, 0.95, 1.0)

loop_rgba = np.repeat(poly_rgba, p_loop_tot, axis=0)
if len(loop_rgba) == n_loops:
    col_attr.data.foreach_set("color", loop_rgba.ravel())

obj.data.materials.clear()
obj.data.materials.append(mat_heat)
if n_polys > 0:
    obj.data.polygons.foreach_set("material_index", np.zeros(n_polys, dtype=np.int32))
bot_sun.hide_render = False
bot_sun.data.energy = 2.0
target.location = (0, 0, size_z * 0.40)
# TRUE low/under-bed angle looking UP at overhangs & ceilings (negative Z!)
cam.location = (dist * 0.82, -dist * 0.92, -dist * 0.30)
do_render(f"{model_name}_v6_heatmap.png")
bot_sun.hide_render = True

# 6. Axial Section Cutaway (Boolean DIFFERENCE assigns mat_cut natively ONLY to cut-plane faces!)
bed.hide_render = False
obj.data.materials.clear()
obj.data.materials.append(mat_body)  # slot 0
obj.data.materials.append(mat_cut)   # slot 1
if n_polys > 0:
    obj.data.polygons.foreach_set("material_index", np.zeros(n_polys, dtype=np.int32))

cut_plane_y = 0.001
cut_size = max_dim * 6.0
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, cut_plane_y - cut_size * 0.5, size_z * 0.5))
cutter = bpy.context.active_object
cutter.scale = (cut_size, cut_size, cut_size)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
cutter.data.materials.append(mat_cut)

bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
bpy.context.view_layer.objects.active = obj

backup_mesh = obj.data.copy()
mod = obj.modifiers.new(name="QACutaway", type='BOOLEAN')
mod.operation = 'DIFFERENCE'
mod.object = cutter
mod.solver = 'MANIFOLD'
bpy.ops.object.modifier_apply(modifier=mod.name)

if len(obj.data.polygons) == 0:
    old_m = obj.data
    obj.data = backup_mesh.copy()
    bpy.data.meshes.remove(old_m)
    mod2 = obj.modifiers.new(name="QACutawayExact", type='BOOLEAN')
    mod2.operation = 'DIFFERENCE'
    mod2.object = cutter
    mod2.solver = 'EXACT'
    bpy.ops.object.modifier_apply(modifier=mod2.name)

if len(obj.data.polygons) == 0:
    # Last-resort fallback: render uncut backup rather than blank sheet
    old_m = obj.data
    obj.data = backup_mesh.copy()
    bpy.data.meshes.remove(old_m)

bpy.data.meshes.remove(backup_mesh)
bpy.data.objects.remove(cutter, do_unlink=True)

target.location = (0, 0, size_z * 0.46)
cam.location = (-dist * 0.55, -dist * 1.25, size_z * 0.58 + dist * 0.28)
do_render(f"{model_name}_v5_cutaway.png")
"""


def render_multiview(
    model_file: str,
    output_dir: str = None,
    keep_individual: bool = False,
    printer: str = None,
    bed_coords: str = "auto",
) -> dict:
    from printer_profiles import normalize_printer_key

    if not os.path.isfile(BLENDER_EXE):
        raise FileNotFoundError(f"Blender executable not found at {BLENDER_EXE}")

    model_path = Path(model_file).resolve()
    if not model_path.exists():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    printer_key = normalize_printer_key(printer)
    model_name = model_path.stem
    out_dir_p = Path(output_dir).resolve() if output_dir else (model_path.parent / "renders")
    out_dir_p.mkdir(parents=True, exist_ok=True)

    temp_stl = None
    placement_bounds_mm = None
    preserve_bed_coords = False
    v1_label = (
        "1. BED PLACEMENT (X2D 256x256 + 20.5mm AUX)"
        if printer_key == "x2d"
        else "1. BED PLACEMENT (256x256 PEI + 18x28 CUTTER)"
    )
    view_files = [
        (v1_label, out_dir_p / f"{model_name}_v1_persp.png"),
        ("2. FRONT ELEVATION (NORMALIZED)", out_dir_p / f"{model_name}_v2_front.png"),
        ("3. SIDE PROFILE (NORMALIZED)", out_dir_p / f"{model_name}_v3_side.png"),
        ("4. BED CONTACT FOOTPRINT (Z=0)", out_dir_p / f"{model_name}_v4_bottom.png"),
        ("5. AXIAL SECTION CUTAWAY (CAVITIES)", out_dir_p / f"{model_name}_v5_cutaway.png"),
        ("6. OVERHANG HEATMAP (GREEN<=45 / RED>60)", out_dir_p / f"{model_name}_v6_heatmap.png"),
    ]

    try:
        render_input = model_path
        if model_path.suffix.lower() in (".3mf", ".step", ".stp"):
            if model_path.suffix.lower() in (".step", ".stp"):
                temp_stl = out_dir_p / f"{model_name}_{os.getpid()}_qa_temp.stl"
                from build123d import export_stl, import_step

                shp = import_step(str(model_path))
                export_stl(shp, str(temp_stl), tolerance=0.01, angular_tolerance=0.1)
            else:
                import numpy as np
                import trimesh

                loaded_sc = trimesh.load(str(model_path), force="scene")
                b_arr = loaded_sc.bounds if getattr(loaded_sc, "bounds", None) is not None else None
                if b_arr is not None:
                    placement_bounds_mm = {
                        "min_mm": [round(float(v), 2) for v in b_arr[0]],
                        "max_mm": [round(float(v), 2) for v in b_arr[1]],
                    }
                    # Preserve plate-space [0..256] x [0..256] coords including small parts in the 18x28 cutter corner (M09)!
                    if bed_coords == "plate":
                        preserve_bed_coords = True
                    elif bed_coords == "centered":
                        preserve_bed_coords = False
                    else:
                        preserve_bed_coords = bool(
                            b_arr[0][0] >= -0.5
                            and b_arr[0][1] >= -0.5
                            and b_arr[1][0] <= 256.5
                            and b_arr[1][1] <= 256.5
                        )
                if isinstance(loaded_sc, trimesh.Scene) and len(loaded_sc.graph.nodes_geometry) > 1:
                    # Preserve distinct parts for per-part AMS color coding in Panels 1-4 (GLB uses Y-up -> rotate -90 X)
                    temp_stl = out_dir_p / f"{model_name}_{os.getpid()}_qa_temp.glb"
                    sc_out = trimesh.Scene()
                    rot_y = trimesh.transformations.rotation_matrix(np.radians(-90.0), [1.0, 0.0, 0.0])
                    for idx_g, node_name in enumerate(loaded_sc.graph.nodes_geometry):
                        mat_g, geom_name = loaded_sc.graph[node_name]
                        geom = loaded_sc.geometry.get(geom_name)
                        if isinstance(geom, trimesh.Trimesh) and len(geom.faces) > 0:
                            gm = geom.copy()
                            if mat_g is not None:
                                gm.apply_transform(mat_g)
                            gm.apply_transform(rot_y)
                            sc_out.add_geometry(gm, node_name=f"ams_part_{idx_g + 1}")
                    sc_out.export(str(temp_stl))
                else:
                    temp_stl = out_dir_p / f"{model_name}_{os.getpid()}_qa_temp.stl"
                    m = loaded_sc.to_geometry() if isinstance(loaded_sc, trimesh.Scene) else loaded_sc
                    m.export(str(temp_stl))
            render_input = temp_stl
        else:
            try:
                import trimesh
                m_raw = trimesh.load(str(model_path), force="scene")
                if getattr(m_raw, "bounds", None) is not None:
                    placement_bounds_mm = {
                        "min_mm": [round(float(v), 2) for v in m_raw.bounds[0]],
                        "max_mm": [round(float(v), 2) for v in m_raw.bounds[1]],
                    }
            except Exception:
                pass

        cmd = [
            BLENDER_EXE,
            "--background",
            "--python-exit-code",
            "1",
            "--python-expr",
            BLENDER_RENDER_SCRIPT,
            "--",
            str(render_input),
            str(out_dir_p),
            model_name,
            printer_key,
            "true" if preserve_bed_coords else "false",
        ]

        print(f"[*] Rendering 6-view Studio & Cavity QA Sheet for '{model_name}'...")
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            print(f"[!] Blender QA render error:\n{res.stderr}", file=sys.stderr)
            raise RuntimeError(f"Blender 6-view QA render failed (exit {res.returncode}).")

        imgs = [Image.open(p) for _, p in view_files]
        try:
            w, h = imgs[0].size
            sheet = Image.new("RGB", (w * 3, h * 2), color=(18, 20, 24))
            draw = ImageDraw.Draw(sheet)

            for idx, ((label, _), im) in enumerate(zip(view_files, imgs)):
                col = idx % 3
                row = idx // 3
                ox, oy = col * w, row * h
                sheet.paste(im, (ox, oy))
                draw.rectangle([ox + 12, oy + 12, ox + 12 + len(label) * 7 + 16, oy + 36], fill=(12, 14, 18))
                badge_col = (255, 130, 80) if "CUTAWAY" in label else ((255, 205, 70) if "HEATMAP" in label else (0, 225, 185))
                draw.text((ox + 20, oy + 18), label, fill=badge_col)
        finally:
            for im in imgs:
                im.close()

        sheet_path = out_dir_p / f"{model_name}_QA_SHEET.png"
        sheet.save(sheet_path, "PNG")
    finally:
        if temp_stl and temp_stl.exists():
            temp_stl.unlink(missing_ok=True)
        if not keep_individual:
            for _, p in view_files:
                if p.exists():
                    p.unlink(missing_ok=True)

    print(f"[+] 6-View Studio & Cavity QA Sheet ready: {sheet_path}")
    return {
        "sheet_path": str(sheet_path),
        "preserve_bed_coords": preserve_bed_coords,
        "placement_bounds_mm": placement_bounds_mm,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="6-View Studio & Cavity QA Renderer (P1S / X2D)")
    parser.add_argument("model", help="Path to .stl / .3mf / .step / .obj / .glb")
    parser.add_argument("out_pos", nargs="?", default=None, help="Optional positional output directory")
    parser.add_argument("--out", dest="out_opt", help="Output directory for QA sheet", default=None)
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer bed overlay ('p1s' or 'x2d')")
    parser.add_argument("--keep-views", action="store_true", help="Keep individual tile PNGs")
    args = parser.parse_args()

    out_dir = args.out_opt or args.out_pos
    try:
        res = render_multiview(args.model, out_dir, keep_individual=args.keep_views, printer=args.printer)
        print(f"QA Sheet: {res['sheet_path']}")
    except Exception as exc:
        print(f"[X] QA render error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
