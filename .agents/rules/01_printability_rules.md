---
trigger: always_on
---

# 3D Printability & Cavity Safety Rules (Bambu Lab P1S)

All 3D models created or modified in this workspace MUST satisfy `scripts/dfm_validator.py`:

1. **Watertight, Single-Manifold Topology, Smooth Cylinders & Valid Genus**:
   - Zero open boundary edges (`is_watertight = True`), zero inverted normals (`volume > 0`), and zero unmerged overlapping boolean shells (`overlapping_unmerged_shells = False`).
   - Euler characteristic must match shell count $k$ and through-hole genus $g$: $\chi = V - E + F = 2(k - g)$. Parts with mounting holes ($g \ge 1$) naturally have $\chi \le 0$.
   - Export CAD `.stl` meshes at `linear_tolerance = 0.002 mm`, `angular_tolerance = 0.025 rad` (cleaning OCCT cache via `BRepTools.Clean_s` and capping `<= 245k` faces) with `enable_arc_fitting = "1"` so curved surfaces have zero visible facets.

2. **Hollow Cavity & Boolean Safety (`Keep-Out Cavity Subtracted Last`)**:
   - **NEVER** union solid primitives (`Cone`/`Cylinder`/`Box` starting at $R = 0$) onto an already-hollow cup, tube, or enclosure — subtract the internal cavity core **LAST** (`finalize_hollow_part`).
   - **NEVER** run `Voxel Remesh` on hollow containers, snap-fits, or screw threads; use `blender_mesh_tools.py surgical-heal` (`MANIFOLD` boolean solver) instead.
   - Internal enclosed cavities must use `<= 45°` conical/teardrop roofs (no flat ceilings `> 15 mm`) and `support_on_build_plate_only = "1"` so supports are never trapped inside.

3. **Wall Thickness Multiples (`0.42 mm` / `0.62 mm`) & Bed Grounding (`Z = 0`)**:
   - Design walls as exact line-width multiples: `0.4 mm` nozzle (`0.42 mm` line -> `0.84`, `1.26`, `1.68`, `2.10 mm`); `0.6 mm` nozzle (`0.62 mm` line -> `1.24`, `1.86`, `2.48`, `3.10`, `3.72 mm`).
   - Ground lowest plane at `Z = 0.00 mm` with `0.6 - 1.2 mm` `45°` anti-elephant-foot chamfers (`elefant_foot_compensation = "0.08"` on `0.4 mm`, `"0.15"` on `0.6 mm`; `xy_hole/contour_compensation = "0"`). Enable `5 mm` outer brim only on small-contact or slender parts.

4. **CoreXY Infill, Spiral Z-Hop, Arachne & Native Bambu Config Schema**:
   - **FORBIDDEN**: `Grid` infill (same-layer nozzle collisions at CoreXY travel speeds). Use `Gyroid` or `Crosshatch`.
   - Use `Arachne` wall generator, `precise_outer_wall = "1"`, `reduce_crossing_wall = "1"`, `seam_position = "back"`, `Spiral` Z-hop (`0.4 mm`), and `reduce_infill_retraction = "0"` on PETG.
   - In `Metadata/project_settings.config`, write all scalars as `str` and per-extruder/plate fields as `list[str]` (never raw Python `int`/`float`), and register every overridden process and filament key in `different_settings_to_system`.
