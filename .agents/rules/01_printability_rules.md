---
trigger: always_on
---

# 3D Printability & Cavity Safety Rules (Bambu Lab P1S)

All 3D models created or modified in this workspace MUST satisfy `scripts/dfm_validator.py`:

1. **Watertight Manifold Topology, Smooth Cylinders & Valid Genus**:
   - Require zero open boundary edges (`is_watertight = True`), positive volume (`volume > 0`), and zero unmerged overlapping shells (`overlapping_unmerged_shells = False`).
   - Match Euler characteristic to shell count $k$ and through-hole genus $g$: $\chi = V - E + F = 2(k - g)$ (parts with mounting holes $g \ge 1$ naturally have $\chi \le 0$).
   - Export CAD `.stl` meshes at `linear_tolerance = 0.002 mm`, `angular_tolerance = 0.025 rad` (clear OCCT cache via `BRepTools.Clean_s`, cap `<= 245k` faces) with `enable_arc_fitting = "1"`.

2. **Hollow Cavity & Boolean Safety (`Keep-Out Cavity Subtracted Last`)**:
   - **NEVER** union solid primitives (`Cone`/`Cylinder`/`Box` starting at $R = 0$) onto an already-hollow cup, tube, or enclosure; subtract the internal cavity core **LAST** (`finalize_hollow_part`).
   - **NEVER** run `Voxel Remesh` on hollow containers, snap-fits, or screw threads; use `blender_mesh_tools.py surgical-heal` (`manifold3d` / Blender `MANIFOLD` boolean solver) instead.
   - Enclosed cavities must use `<= 45°` conical/teardrop roofs (no flat ceilings `> 15 mm`), `Teardrop` profiles for horizontal holes `Ø > 6 mm`, and `support_on_build_plate_only = "1"`.

3. **Wall Multiples (`0.42 / 0.62 mm`) & Bed Grounding (`Z = 0`)**:
   - Design walls as exact line-width multiples: `0.4 mm` nozzle (`0.42 mm` -> `0.84`, `1.26`, `1.68`, `2.10 mm`); `0.6 mm` nozzle (`0.62 mm` -> `1.24`, `1.86`, `2.48`, `3.10`, `3.72 mm`).
   - Ground lowest plane at `Z = 0.00 mm` with `0.6 - 1.2 mm` `45°` anti-elephant-foot chamfers (`elefant_foot_compensation = "0.08"` on `0.4 mm`, `"0.15"` on `0.6 mm`; `xy_hole/contour_compensation = "0"`). Enable `5 mm` outer brim only on small-contact or slender parts.

4. **CoreXY Slicing, Config Schema & Naming Hygiene**:
   - **FORBIDDEN**: `Grid` infill (use `Gyroid` or `Crosshatch`). Use `Arachne`, `precise_outer_wall = "1"`, `reduce_crossing_wall = "1"`, `seam_position = "back"`, `Spiral` Z-hop (`0.4 mm`), and `reduce_infill_retraction = "0"` on PETG.
   - In `Metadata/project_settings.config`, write all scalars as `str` and per-extruder/plate fields as `list[str]` (never raw `int`/`float`), synchronize `print_settings_id`, `process_settings_id`, and `default_print_profile`, and register all overrides in `different_settings_to_system`.
   - Strip forbidden characters `<>:/\|?*"` from `.3mf` `<metadata key="plater_name">` and `Title`.
