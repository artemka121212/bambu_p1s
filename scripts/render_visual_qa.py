"""
6-View Studio & Cavity QA Renderer (Blender 5.2 Headless)
---------------------------------------------------------
Generates a single 3x2 high-contrast Engineering QA Contact Sheet:
1. PERSPECTIVE (on 256x256mm Textured PEI + 18x28mm Cutter Zone)
2. FRONT ELEVATION
3. SIDE PROFILE
4. BED CONTACT FOOTPRINT (Z=0)
5. AXIAL SECTION CUTAWAY (Coral cut-plane exposing internal cavities, threads & wall thickness)
6. OVERHANG HEATMAP (Green <=45° safe | Amber 45-60° | Red >60° ceilings needing support/chamfer)

Cleans up intermediate single-angle PNGs by default to enforce Zero Clutter.
"""

import sys
import os
import subprocess
import argparse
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
import bmesh
import math
import os
import sys
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
model_path = args[0]
out_dir = args[1]
model_name = args[2]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.resolution_x = 800
scene.render.resolution_y = 600
scene.render.image_settings.file_format = 'PNG'

world = bpy.data.worlds.new("QAWorld")
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs['Color'].default_value = (0.045, 0.05, 0.06, 1.0)
scene.world = world

# Import mesh (.stl or .obj)
ext = os.path.splitext(model_path)[1].lower()
if ext == '.stl':
    bpy.ops.wm.stl_import(filepath=model_path)
elif ext == '.obj':
    bpy.ops.wm.obj_import(filepath=model_path)
else:
    raise ValueError("Unsupported format for Blender QA script: " + ext)

mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH']
if not mesh_objs:
    raise RuntimeError("No mesh objects found in " + model_path)

bpy.ops.object.select_all(action='DESELECT')
for o in mesh_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = mesh_objs[0]
if len(mesh_objs) > 1:
    bpy.ops.object.join()

obj = bpy.context.active_object
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# Materials
mat_body = bpy.data.materials.new(name="PLA_Studio")
mat_body.use_nodes = True
bsdf = mat_body.node_tree.nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.86, 0.89, 0.93, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.32

mat_cut = bpy.data.materials.new(name="CutSection_Coral")
mat_cut.use_nodes = True
bsdf_cut = mat_cut.node_tree.nodes.get("Principled BSDF")
if bsdf_cut:
    bsdf_cut.inputs['Base Color'].default_value = (0.98, 0.30, 0.14, 1.0)
    bsdf_cut.inputs['Roughness'].default_value = 0.45
    if 'Emission Color' in bsdf_cut.inputs:
        bsdf_cut.inputs['Emission Color'].default_value = (0.98, 0.30, 0.14, 1.0)
        bsdf_cut.inputs['Emission Strength'].default_value = 0.35

# Overhang Heatmap Material (Vertex Color driven for 100% EEVEE/Cycles compatibility)
mat_heat = bpy.data.materials.new(name="OverhangHeatmap")
mat_heat.use_nodes = True
nt = mat_heat.node_tree
bsdf_h = nt.nodes.get("Principled BSDF")
vcol_node = nt.nodes.new(type="ShaderNodeVertexColor")
vcol_node.layer_name = "OverhangCol"
nt.links.new(vcol_node.outputs["Color"], bsdf_h.inputs["Base Color"])
bsdf_h.inputs["Roughness"].default_value = 0.45

obj.data.materials.clear()
obj.data.materials.append(mat_body)

# Compute bounding box & ground at Z=0, center XY
verts_world = [obj.matrix_world @ v.co for v in obj.data.vertices]
min_x, max_x = min(v.x for v in verts_world), max(v.x for v in verts_world)
min_y, max_y = min(v.y for v in verts_world), max(v.y for v in verts_world)
min_z, max_z = min(v.z for v in verts_world), max(v.z for v in verts_world)

cx = (min_x + max_x) / 2.0
cy = (min_y + max_y) / 2.0
obj.location = (-cx, -cy, -min_z)
bpy.ops.object.transform_apply(location=True)

size_x = max_x - min_x
size_y = max_y - min_y
size_z = max_z - min_z
max_dim = max(size_x, size_y, size_z, 24.0)

# Build Plate: Bambu Textured PEI (256 x 256 mm) + 18x28mm Front-Left Cutter Exclusion Zone
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, -1.0))
bed = bpy.context.active_object
bed.scale = (256.0, 256.0, 2.0)
mat_bed = bpy.data.materials.new("PEI_Bed")
mat_bed.use_nodes = True
b_bsdf = mat_bed.node_tree.nodes.get("Principled BSDF")
if b_bsdf:
    b_bsdf.inputs['Base Color'].default_value = (0.11, 0.12, 0.13, 1.0)
    b_bsdf.inputs['Roughness'].default_value = 0.88
bed.data.materials.append(mat_bed)

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-128.0 + 9.0, -128.0 + 14.0, 0.05))
cutter_zone = bpy.context.active_object
cutter_zone.scale = (18.0, 28.0, 0.15)
mat_cz = bpy.data.materials.new("CutterZone")
mat_cz.use_nodes = True
cz_bsdf = mat_cz.node_tree.nodes.get("Principled BSDF")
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

# Camera with Track-To target at part center so framing is always exact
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

# 1. Perspective (Isometric on PEI Plate)
cam.location = (dist * 0.88, -dist * 0.98, size_z * 0.45 + dist * 0.65)
do_render(f"{model_name}_v1_persp.png")

# 2. Front Elevation
cam.location = (0, -dist * 1.35, size_z * 0.48)
do_render(f"{model_name}_v2_front.png")

# 3. Side Profile
cam.location = (dist * 1.35, 0, size_z * 0.48)
do_render(f"{model_name}_v3_side.png")

# 4. Bottom Bed Contact (Z=0)
bed.hide_render = True
cutter_zone.hide_render = True
target.location = (0, 0, 0)
bpy.ops.object.light_add(type='SUN', location=(0, 0, -150))
bot_sun = bpy.context.active_object
bot_sun.data.energy = 3.0
bot_sun.rotation_euler = (math.radians(180), 0, 0)
ttc.up_axis = 'UP_Y'
cam.location = (0, -0.01, -max(size_x, size_y, 24.0) * 1.85)
do_render(f"{model_name}_v4_bottom.png")
bot_sun.hide_render = True

# 5. Overhang Heatmap View (low-angle perspective highlighting undersides & ceilings)
# Paint per-corner overhang colors:
# - Bed contact (z < 0.35 & nz < -0.88): Cyan-Blue (0.15, 0.65, 0.95)
# - Safe (nz >= -0.707, <=45 deg): Emerald Green (0.18, 0.78, 0.38)
# - Caution (-0.866 <= nz < -0.707, 45..60 deg): Amber (0.95, 0.72, 0.12)
# - Critical overhang / flat ceiling (nz < -0.866, >60 deg): Crimson Red (0.95, 0.14, 0.16)
col_attr = obj.data.color_attributes.new(name="OverhangCol", type='BYTE_COLOR', domain='CORNER')
polys = obj.data.polygons
verts = obj.data.vertices
for poly in polys:
    nz = poly.normal.z
    cz = poly.center.z
    if cz < 0.35 and nz < -0.88:
        rgba = (0.15, 0.65, 0.95, 1.0)
    elif nz >= -0.7071:
        rgba = (0.18, 0.78, 0.38, 1.0)
    elif nz >= -0.8660:
        rgba = (0.96, 0.70, 0.10, 1.0)
    else:
        rgba = (0.95, 0.12, 0.14, 1.0)
    for loop_idx in poly.loop_indices:
        col_attr.data[loop_idx].color = rgba

obj.data.materials[0] = mat_heat
target.location = (0, 0, size_z * 0.45)
cam.location = (dist * 0.85, -dist * 0.95, max(size_z * 0.15, -dist * 0.25))
do_render(f"{model_name}_v6_heatmap.png")

# 6. Axial Section Cutaway (slice front half Y < 0 via Boolean Difference to cap solid walls & expose cavities)
bed.hide_render = False
obj.data.materials.clear()
obj.data.materials.append(mat_body)  # slot 0
obj.data.materials.append(mat_cut)   # slot 1
for poly in obj.data.polygons:
    poly.material_index = 0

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
try:
    mod.solver = 'MANIFOLD'
except Exception:
    mod.solver = 'EXACT'
bpy.ops.object.modifier_apply(modifier=mod.name)

# Fallback to EXACT solver if MANIFOLD produced empty mesh on non-watertight input
if len(obj.data.polygons) == 0:
    obj.data = backup_mesh.copy()
    mod2 = obj.modifiers.new(name="QACutawayExact", type='BOOLEAN')
    mod2.operation = 'DIFFERENCE'
    mod2.object = cutter
    mod2.solver = 'EXACT'
    bpy.ops.object.modifier_apply(modifier=mod2.name)

bpy.data.meshes.remove(backup_mesh)
bpy.data.objects.remove(cutter, do_unlink=True)

for poly in obj.data.polygons:
    if abs(poly.center.y - cut_plane_y) < 0.08 and poly.normal.y < -0.90:
        poly.material_index = 1

target.location = (0, 0, size_z * 0.46)
cam.location = (-dist * 0.55, -dist * 1.25, size_z * 0.58 + dist * 0.28)
do_render(f"{model_name}_v5_cutaway.png")
"""


def render_multiview(model_file: str, output_dir: str = None, keep_individual: bool = False) -> dict:
    model_path = Path(model_file).resolve()
    if not model_path.exists():
        raise FileNotFoundError(f"Model file not found: {model_path}")

    model_name = model_path.stem
    output_dir = Path(output_dir).resolve() if output_dir else (model_path.parent / "renders")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Convert .3mf or .step to clean temporary STL for headless Blender
    temp_stl = None
    render_input = model_path
    if model_path.suffix.lower() in [".3mf", ".step", ".stp"]:
        temp_stl = output_dir / f"{model_name}_qa_temp.stl"
        if model_path.suffix.lower() in [".step", ".stp"]:
            from build123d import import_step, export_stl
            shp = import_step(str(model_path))
            export_stl(shp, str(temp_stl), tolerance=0.01, angular_tolerance=0.1)
        else:
            import trimesh
            m = trimesh.load(str(model_path), force="mesh")
            m.export(str(temp_stl))
        render_input = temp_stl

    cmd = [
        BLENDER_EXE,
        "--background",
        "--python-expr",
        BLENDER_RENDER_SCRIPT,
        "--",
        str(render_input),
        str(output_dir),
        model_name
    ]

    print(f"[*] Rendering 6-view Studio & Cavity QA Sheet for '{model_name}'...")
    res = subprocess.run(cmd, capture_output=True, text=True)

    if temp_stl and temp_stl.exists():
        try:
            temp_stl.unlink()
        except Exception:
            pass

    if res.returncode != 0:
        print(f"[!] Blender QA render error:\n{res.stderr}", file=sys.stderr)
        raise RuntimeError("Blender 6-view QA render failed.")

    view_files = [
        ("1. PERSPECTIVE (256x256 PEI + 18x28 CUTTER)", output_dir / f"{model_name}_v1_persp.png"),
        ("2. FRONT ELEVATION", output_dir / f"{model_name}_v2_front.png"),
        ("3. SIDE PROFILE", output_dir / f"{model_name}_v3_side.png"),
        ("4. BED CONTACT FOOTPRINT (Z=0)", output_dir / f"{model_name}_v4_bottom.png"),
        ("5. AXIAL SECTION CUTAWAY (CAVITIES)", output_dir / f"{model_name}_v5_cutaway.png"),
        ("6. OVERHANG HEATMAP (GREEN<=45 / RED>60)", output_dir / f"{model_name}_v6_heatmap.png"),
    ]

    imgs = [Image.open(p) for _, p in view_files]
    w, h = imgs[0].size
    sheet = Image.new("RGB", (w * 3, h * 2), color=(18, 20, 24))
    draw = ImageDraw.Draw(sheet)

    for idx, ((label, _), im) in enumerate(zip(view_files, imgs)):
        col = idx % 3
        row = idx // 3
        ox, oy = col * w, row * h
        sheet.paste(im, (ox, oy))
        im.close()
        draw.rectangle([ox + 12, oy + 12, ox + 12 + len(label) * 7 + 16, oy + 36], fill=(12, 14, 18))
        badge_col = (255, 130, 80) if "CUTAWAY" in label else ((255, 205, 70) if "HEATMAP" in label else (0, 225, 185))
        draw.text((ox + 20, oy + 18), label, fill=badge_col)

    sheet_path = output_dir / f"{model_name}_QA_SHEET.png"
    sheet.save(sheet_path, "PNG")

    if not keep_individual:
        for _, p in view_files:
            try:
                p.unlink()
            except Exception:
                pass

    print(f"[+] 6-View Studio & Cavity QA Sheet ready: {sheet_path}")
    return {"sheet_path": str(sheet_path)}


def main():
    parser = argparse.ArgumentParser(description="6-View Studio & Cavity QA Renderer")
    parser.add_argument("model", help="Path to .stl / .3mf / .step / .obj")
    parser.add_argument("--out", help="Output directory for QA sheet", default=None)
    parser.add_argument("--keep-views", action="store_true", help="Keep individual tile PNGs")
    args = parser.parse_args()

    res = render_multiview(args.model, args.out, keep_individual=args.keep_views)
    print(f"QA Sheet: {res['sheet_path']}")


if __name__ == "__main__":
    main()
