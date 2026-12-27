---
name: bambu-slicer
description: >-
  Zero-warning Bambu Studio .3mf project packaging, nozzle-aware DFM cavity blocking,
  smart auto-orientation, multi-nozzle (0.2–0.8 mm) calibrated filament + M900 PA injection,
  multi-slot AMS & true PLA/PETG breakaway --dual interface, headless CLI G-code verification,
  and deep G-code audit for Bambu Lab P1S.
---

# Bambu Studio Master Slicer & Verified `.3mf` Builder Skill

Builds a production-ready `.3mf` in `output/` via [bambu_project_builder.py](..\..\..\scripts\bambu_project_builder.py), backed by headless Bambu Studio `--slice 0` (or optional OrcaSlicer `2.5+` via `--slicer orca`) and [gcode_inspector.py](..\..\..\scripts\gcode_inspector.py) G-code verification.

## Common Commands

```powershell
# Precision part on 0.4 mm nozzle (BS 2.9.2 Rapid PETG @ 240 °C / 75 °C / K=0.036)
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision

# Structural panel on 0.6 mm nozzle (230→235 °C / Flow 0.945 / K=0.025)
python scripts/bambu_project_builder.py panel.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical

# True 2-slot PLA/PETG zero-gap breakaway support interface (--dual)
python scripts/bambu_project_builder.py overhang_part.step --material petg_rapid_bs29 --dual --ams-slots 1 2

# Multi-object AMS color assignment & print-by-object
python scripts/bambu_project_builder.py body.stl inlay.stl --ams-slots 1 2 --print-sequence by-object --out multi.3mf

# Embedded magnet/nut pause (M400 U1), Scarf Seam, Top Ironing & BS 2.9+ features
python scripts/bambu_project_builder.py case.step --material petg_rapid_bs29 --pause-at-z 4.0 --scarf-seam contour --ironing topmost --support-ironing --counterbore-bridging partiallybridge --alternate-extra-wall --fuzzy-skin outer --fuzzy-noise perlin

# Height-triggered color swaps & G-code post-processing (BrickLayers + Sine Infill, ZAA, Non-Planar Ironing, Layer Rescue)
python scripts/bambu_project_builder.py bracket.step --brick-layers --color-swap 2.0:2 4.0:3
python scripts/gcode_postprocess.py brick-layers output/bracket.gcode.3mf --sine-infill
python scripts/gcode_postprocess.py zaa output/bracket.gcode.3mf
python scripts/gcode_postprocess.py non-planar-ironing output/bracket.gcode.3mf
python scripts/gcode_postprocess.py layer-rescue output/bracket.gcode.3mf --resume-z 12.4

# Fast-Start, Quiet/Night Mode, Post-Print Venting & optional OrcaSlicer 2.5+ Z-Contouring
python scripts/bambu_project_builder.py coupon.stl --material petg_rapid_bs29 --fast-start --quiet --vent-after 180
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.4 --slicer orca --z-contouring
```

## Built-In Engineering Safeguards
1. **Nozzle-Aware DFM Cavity Blocker & Safe Healing**:
   - Runs `dfm_validator.py` (`--nozzle 0.2|0.4|0.6|0.8`) before packaging and blocks plugged cavities.
   - Repairs minor non-manifold seams via `manifold3d` / Blender `surgical-heal` (never destructive `Voxel Remesh`).
2. **Container & Thread Axis Protection**:
   - [auto_orienter.py](..\..\..\scripts\auto_orienter.py) enforces `256 × 256 × 250 mm` safe printable limits, `0..18 × 0..28 mm` cutter exclusion zone, and locks upright `Z` on open-top hollow cups (`--lock-z`).
3. **Native Bambu C++ Schema, Multi-Slot AMS & `M900` PA Protection**:
   - Strict `str` / `list[str]` schema, 3-key process sync, `different_settings_to_system` registration, explicit `M900` PA in `filament_start_gcode`, `Slope/Spiral Lift`, calibrated exhaust PWM, and `Aux Fan = 0%` on PETG.
   - `--dual` configures a 2-filament breakaway interface (`support_filament="0"`, `support_interface_filament="2"`, `support_top_z_distance="0"`, `flush_volumes_matrix=["0","750","750","0"]`, `Aux = 0%` on both slots).
4. **Headless CLI `--slice 0` + Deep G-Code Audit (`gcode_inspector.py`)**:
   - Confirms `return_code == 0`, empty `warning_message`, extracts exact grams & minutes, and audits `.gcode` for `M900`, `Aux Fan == 0` on PETG, exhaust PWM, cutter-zone clearance, short layers, and long bridges.
