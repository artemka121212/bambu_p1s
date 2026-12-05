---
name: visual-inspection
description: >-
  2D Visual Gate blueprints, axial cavity cutaway cross-sections, overhang heatmaps, and
  6-view studio QA rendering using Blender 5.2 and Matplotlib. Use before 3D modeling (2D Gate)
  and before slicing (6-view QA) to visually verify proportions, cavities, wall thickness,
  bed footprint, and overhangs.
---

# Visual Inspection, 2D Gate & Cavity X-Ray Skill

Provides two mandatory visual checkpoints so zero filament or time is wasted on blind 3D builds or hidden internal defects.

---

## Stage 1: 2D Visual Gate & Engineering Cavity Blueprint (`render_2d_blueprint.py`)

Per **Principle #1 (Visual Gate First)**, render a 2D preview and get user confirmation before complex 3D ornament/relief builds, or inspect exact 2D millimeter cross-sections of hollow parts:

```powershell
# 1A. Preview an analytic 2D SVG vector pattern/ornament before 3D projection:
python scripts\render_2d_blueprint.py "pattern.svg"

# 1B. Render 3-panel 2D XY/XZ Cavity Section & Z-Continuity Plot for any .step/.stl/.3mf:
python scripts\render_2d_blueprint.py "models\demo_p1s_mounting_bracket.step"
```
**What to verify in the 3-panel 2D Blueprint**:
- Panel 2 (`Axial XZ Cavity Section`): verify uniform wall thickness, clean floor deboss depth (`0.4 - 0.6 mm`), and unobstructed bores.
- Panel 3 (`Z-Cavity Continuity Profile`): confirm the orange hollow cavity curve does not unexpectedly drop to `0 mm²` mid-part (proving zero internal plugs!).

---

## Stage 2: 6-View Studio & Cavity QA Sheet (`render_visual_qa.py`)

Generates a single `2400 x 1200` 6-panel QA card (`<name>_QA_SHEET.png`) and automatically cleans up temporary tile PNGs:

```powershell
python scripts\render_visual_qa.py "output\my_part.3mf"
```

### Mandatory VLM Self-Audit Checklist Across All 6 Panels
Before showing a model to the user, **inspect `*_2D_BLUEPRINT.png` and `*_QA_SHEET.png` via `read_file`** (for single-part builds) — or, on multi-plate projects and long (`>150k`-token) sessions, **delegate adversarial visual inspection to a fresh `visual_inspector` / `research` subagent returning a strict text-only `VERDICT: PASS / FAIL`** so bulk PNGs never bloat the main context:
1. **Perspective (`256x256 PEI + 18x28 Cutter`)**: verify scale on the plate and clearance from the red front-left `18 x 28 mm` filament cutter zone.
2. **Front Elevation**: verify vertical symmetry, upright non-mirrored text/relief orientation, and clean framing rings.
3. **Side Profile**: verify height-to-base stability for CoreXY accelerations.
4. **Bed Contact Footprint (`Z = 0`)**: confirm a wide, planar contact patch (not resting on a single edge or vertex!).
5. **Axial Section Cutaway (Coral Cross-Section)**: inspect the bright coral cut plane — verify internal hollow chambers, threads, and zero unintended internal diaphragms.
6. **Overhang Heatmap**:
   - **Cyan-Blue**: flat `Z = 0` bed contact.
   - **Green (`<= 45°`)**: 100% self-supporting.
   - **Amber (`45° - 60°`)**: printable with slowed outer walls (`60 - 80 mm/s`).
   - **Red (`> 60°` / horizontal ceilings)**: requires `45°` CAD chamfer/arch redesign or tree supports on build plate.
