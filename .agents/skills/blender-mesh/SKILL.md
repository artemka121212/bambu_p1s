---
name: blender-mesh
description: >-
  Headless Blender 5.2 mesh processing, cavity-safe surgical mesh healing, organic voxel
  remeshing, hollowing, and polycount decimation. Use when repairing non-manifold STLs,
  unifying multi-shell booleans without plugging cavities, or preparing organic AI sculptures.
---

# Blender 5.2 Mesh Processing & Cavity-Safe Healing Skill

Connects to headless Blender 5.2 via [blender_mesh_tools.py](..\..\..\scripts\blender_mesh_tools.py).

## Critical Rule: Choose the Right Healing Mode!

- **NEVER run `remesh` (Voxel Remesh) on hollow containers, threaded caps, snap-fits, or CAD parts!** Voxel remeshing melts screw threads, rounds off analytic `45°` chamfers, tears thin partitions (`< 0.7 mm`), and plugs narrow channels.
- **ALWAYS use `surgical-heal` for mechanical, architectural, or hollow models.**
- **Inward-Only Solidify & Pinhole Sealing Before Voxel Remesh**: When thickening open single-sided AI or imported shells prior to `Voxel Remesh`, always use **`Solidify(offset = -1.0)`** (inward-only — never `offset = 0.0`, which inflates corners/roofs outward into print-failing spikes), and seal single-triangle pinholes (`holes_fill` or symmetrical backing plug) **before** `Voxel Remesh` so they never carve hollow caves/trapped overhangs. Keep precision vertex merges at `1e-6` + `dissolve_degenerate` + `recalc_face_normals` so chamfers stay sharp.

---

## CLI Commands

### 1. Cavity-Safe Surgical Heal (DEFAULT for CAD, Containers & Boolean Assemblies)
Merges micro-seams (`0.0005 mm`), removes degenerate zero-area faces and tiny floating dust, closes **only** open boundary loops, and runs **Exact `MANIFOLD` Boolean Self-Union** across overlapping shells while preserving 100% of internal cavities, flat quads, and threads:
```powershell
python scripts\blender_mesh_tools.py surgical-heal --input "projects\my_part\models\raw.stl" --output "projects\my_part\models\clean.stl"
```

### 2. Organic Voxel Remesh (STRICTLY for Solid Sculptures & Raw AI Meshes)
Seals chaotic non-manifold AI surfaces (`Trellis 2` / `Hunyuan3D`), optionally slices a flat `Z = 0` foot (`--bed-cut`), and **automatically decimates meshes above `250k` faces** so STL files never bloat to `100+ MB`:
```powershell
python scripts\blender_mesh_tools.py remesh --input "raw_ai.stl" --output "solid_ai.stl" --voxel 0.25 --bed-cut 0.4
```

### 3. Hollow Shell for Large Sculptures (`hollow-shell`)
Converts a bulky solid figurine into a uniform hollow shell (`--wall 2.4` mm) with a bottom vent/drain hole at `Z = 0` (`--drain-radius 4.0` mm):
```powershell
python scripts\blender_mesh_tools.py hollow-shell --input "statue.stl" --output "statue_hollow.stl" --wall 2.4 --drain-radius 4.0
```

### 4. Polycount Decimation (`decimate`)
```powershell
python scripts\blender_mesh_tools.py decimate --input "high_poly.stl" --output "opt.stl" --ratio 0.35
```

## Verification Step
Always run `python scripts\dfm_validator.py <output.stl>` after any Blender operation to confirm `PASSED [READY FOR BAMBU P1S]`.
