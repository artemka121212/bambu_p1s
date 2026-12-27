---
name: cad-modeling
description: >-
  Parametric CAD solid modeling for Bambu Lab P1S 3D printing using build123d and OpenCASCADE.
  Use when designing dimensional parts, hollow containers, threaded tubes, enclosures, brackets,
  snap-fits, or precision mechanical components with exact FDM tolerances.
---

# Parametric CAD Modeling Skill (`build123d` & Analytic FDM DFM)

Designs exact B-rep `.step` and watertight `.stl`/`.3mf` solids tailored for the Bambu Lab P1S (`0.4 mm` nozzle, Textured PEI plate).

For exact fastener clearances, brass heat-set insert pockets, magnet pockets, and FDM thread profiles, read [p1s_fits_and_fasteners.md](./references/p1s_fits_and_fasteners.md).

## Mandatory Hollow & Cavity Design Rules

1. **Golden Rule — Keep-Out Cavity Subtracted LAST (`finalize_hollow_part`)**:
   - **NEVER** union solid primitives (`Cone`, `Cylinder`, `Box` starting at `R = 0`) onto an already-hollow cup, tube, or enclosure — doing so creates an invisible solid diaphragm plugging the interior!
   - **ALWAYS** construct the complete `outer_solid` first (including all framing rings, `45°` chamfers, ribs, and outer reliefs), construct the `inner_cavity_core` second, and subtract the cavity **as the final operation**:
     ```python
     from build123d import *
     from cad_core import export_cad_part, finalize_hollow_part

     with BuildPart() as outer:
         Cylinder(radius=28.0, height=60.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
         # Outer collar with 45-deg self-supporting bottom chamfer
         with Locations((0, 0, 35.0)):
             Cone(bottom_radius=28.0, top_radius=30.0, height=2.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
         chamfer(outer.part.faces().sort_by(Axis.Z)[0].edges(), length=0.8)

     with BuildPart() as cavity:
         with Locations((0, 0, 2.4)):
             Cylinder(radius=25.0, height=60.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

     part = finalize_hollow_part(outer.part, cavity.part)
     export_cad_part(part, "clean_hollow_cup", target_dir="projects/my_cup/models")
     ```

2. **Self-Supporting Internal Ceilings & Horizontal Bores**:
   - **Enclosed Cavities**: Never put a flat horizontal roof (`> 15 mm` span) inside a closed chamber where supports cannot be removed. Cap closed cavities with a **`<= 45°` conical or vaulted roof**.
   - **Horizontal Holes (`Ø > 6 mm`)**: Circular horizontal holes sag at the top tangent. Use `make_teardrop_face(radius, truncate_bridge=True)` from [cad_core.py](..\..\..\scripts\cad_core.py) for support-free roundness.
   - **Upside-Down Counterbores**: Never print a screw counterbore ledge in mid-air. Use `make_sacrificial_counterbore_cutter(...)` (`2-layer` `0.20 mm` sequential cross-bridge).

3. **Wall Thickness & Nozzle Multiples (`0.42 mm` Line Width)**:
   - Design thin walls as exact multiples of `0.42 mm` via `wall_thickness_for_perimeters(n)`:
     - `2` walls = `0.84 mm` (lightweight covers/dividers)
     - `3` walls = `1.26 mm` (standard containers & enclosures)
     - `4` walls = `1.68 mm` (threaded collars & snap-fit housings)
     - `5` walls = `2.10 mm` (structural brackets)
   - When debossing text or ornaments into a wall, maintain **at least `1.0 mm` remaining backing wall** behind the groove (`deboss_depth = 0.4..0.6 mm`).

4. **Bed Chamfers & Layer Anisotropy**:
   - Apply `0.6 - 1.2 mm` **`45°` chamfers** (never fillets!) on `Z = 0` bottom edges to prevent elephant's foot and steep `70-80°` overhang curls on layer 1–3.
   - Orient snap-fit cantilevers and load-bearing clips so bending stress runs along continuous `XY` perimeters, **never** pulling `Z` layers apart.

5. **No-Raster Rule for Geometric Patterns & Reliefs**:
   - **NEVER** trace bitmaps (`cv2.findContours`) for stars, lattices, logos, or text.
   - Build vector patterns analytically (`shapely.set_precision(geom, 0.001)`) and project onto cylinders via [cylinder_projector.py](..\..\..\scripts\cylinder_projector.py).

## Exporting, Assembly Joinery & Fit-Check Coupons

- `export_cad_part(part, name)` in [cad_core.py](..\..\..\scripts\cad_core.py) automatically centers `XY` and grounds `Z = 0` on the B-rep solid **before** writing `.step`, `.stl`, and `.3mf`, then runs `dfm_validator.py`.
- For multi-part assemblies, oversized parts (`> 256 mm`), Gridfinity bins, `openGrid` tiles/snaps, `bd_warehouse.thread` metric threads, plate auto-nesting, or 5-minute tolerance test slices (`create_fit_check_coupon`), read `.agents/skills/assembly-and-joinery/SKILL.md` and use [assembly_core.py](..\..\..\scripts\assembly_core.py).
- Embedded hardware & FDM mechanisms in [cad_core.py](..\..\..\scripts\cad_core.py): `make_embedded_magnet_cavity(...)` and `make_captive_nut_pocket(...)` (returning layer-snapped `pause_z` for `--pause-at-z`), `make_cantilever_snap_fit(...)` (with PETG/PLA flexural strain check), and `make_pip_hinge(...)` (print-in-place `45°` conical hinge).
- Rapid filament calibration card & profile saving: [calibration_suite.py](..\..\..\scripts\calibration_suite.py) (`generate` / `save-profile`).
- Always inspect generated `2D_BLUEPRINT.png` / `QA_SHEET.png` via `read_file` before reporting a CAD build as ready.
