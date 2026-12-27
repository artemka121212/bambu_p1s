---
name: bambu-slicer
description: >-
  Zero-warning Bambu Studio .3mf project packaging, nozzle-aware DFM cavity blocking,
  smart auto-orientation, dual-nozzle (0.4mm & 0.6mm) calibrated filament + M900 PA injection,
  multi-slot AMS & true PLA/PETG breakaway --dual interface, headless CLI G-code verification,
  and deep G-code audit for Bambu Lab P1S.
---

# Bambu Studio Master Slicer & Verified `.3mf` Builder Skill

Builds a single, production-ready `.3mf` in `output\` via [bambu_project_builder.py](..\..\..\scripts\bambu_project_builder.py), backed by real `bambu-studio.exe --slice 0` and [gcode_inspector.py](..\..\..\scripts\gcode_inspector.py) G-code verification.

## Mandatory Pre-Flight Step
1. Query live AMS spools & humidity first (unless printer is offline):
   ```powershell
   python scripts\bambu_p1s_client.py status
   ```
   Verify `ams_humidity >= 3` (`Grade A–C`; warn if `<= 2 / Grade D–E` with PETG loaded).
2. Build the verified `.3mf` project:
   ```powershell
   # Single precision model (0.4mm nozzle, Black PETG-HF @ 240°C / 75°C / K=0.035):
   python scripts\bambu_project_builder.py "part.step" --material black_petg_hf_calibrated --nozzle 0.4 --mode precision --ams-slot 1

   # Structural panel on 0.6mm nozzle (Generic PETG HF @BBL P1S 0.6 nozzle, K=0.024):
   python scripts\bambu_project_builder.py "panel.step" --material black_petg_hf_calibrated --nozzle 0.6 --mode mechanical --ams-slot 1

   # True 2-slot PLA/PETG zero-gap breakaway support interface (--dual):
   python scripts\bambu_project_builder.py "overhang_part.step" --material black_petg_hf_calibrated --dual --ams-slots 1 2

   # Multi-object AMS color assignment & print-by-object:
   python scripts\bambu_project_builder.py "body.stl" "inlay.stl" --ams-slots 1 2 --print-sequence by-object --out "multi.3mf"

   # Embedded magnet/nut pause (M400 U1), Scarf Seam, Top Ironing, Bambu Studio 2.9+ features (Perlin fuzzy skin, counterbore bridging, support ironing, consistent_surface cooling, alternating extra wall):
   python scripts\bambu_project_builder.py "case.step" --material petg_rapid_bs29 --pause-at-z 4.0 --scarf-seam contour --ironing topmost --support-ironing --counterbore-bridging partiallybridge --alternate-extra-wall --fuzzy-skin outer --fuzzy-noise perlin

   # Height-triggered color swaps & G-code post-processing (BrickLayers + Sine-Wave Infill, ZAA, Non-Planar Ironing, Layer Rescue):
   python scripts\bambu_project_builder.py "bracket.step" --brick-layers --color-swap 2.0:2 4.0:3
   python scripts\gcode_postprocess.py brick-layers "output\bracket.gcode.3mf" --sine-infill
   python scripts\gcode_postprocess.py zaa "output\bracket.gcode.3mf"
   python scripts\gcode_postprocess.py non-planar-ironing "output\bracket.gcode.3mf"
   python scripts\gcode_postprocess.py layer-rescue "output\bracket.gcode.3mf" --resume-z 12.4

   # Fast-Start (rapid tests/coupons), Quiet/Night Mode, Post-Print Chamber Venting, OrcaSlicer 2.5+ Z-Contouring & Spool Ledger auto-profile:
   python scripts\bambu_project_builder.py "coupon.stl" --material auto --ams-slot 1 --fast-start --quiet --vent-after 180
   python scripts\bambu_project_builder.py "part.step" --material petg_rapid_bs29 --nozzle 0.4 --slicer orca --z-contouring

   # Bambu Lab X2D (--printer x2d): high-flow Rapid PETG (26/30 mm³/s), zero-purge dual-nozzle breakaway, and 65 °C active chamber ASA:
   python scripts\bambu_project_builder.py "part.step" --printer x2d --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical
   python scripts\bambu_project_builder.py "overhang.step" --printer x2d --material petg_rapid_bs29 --dual
   python scripts\bambu_project_builder.py "outdoor.step" --printer x2d --material elegoo_asa_abs --chamber-temp 65
   ```

## Built-In Engineering Safeguards
1. **Nozzle-Aware DFM Cavity Blocker & Safe Healing**:
   - Runs `dfm_validator.py` (`--nozzle 0.2|0.4|0.6|0.8`, e.g. `0.4 mm` -> `0.40/0.84 mm`; `0.6 mm` -> `0.60/1.24 mm`) before packaging and **blocks** plugged cavities.
   - Repairs minor non-manifold seams via **`manifold3d` / Blender `surgical-heal`** (never destructive `Voxel Remesh`).
2. **Container & Thread Axis Protection**:
   - [auto_orienter.py](..\..\..\scripts\auto_orienter.py) enforces `256 × 256 × 250 mm` safe printable limits, `0..18 × 0..28 mm` cutter exclusion zone, and locks upright `Z` on open-top hollow cups (`--lock-z`).
3. **Native Bambu C++ Schema, Multi-Slot AMS & `M900` PA Protection**:
   - Strict `str` / `list[str]` schema, 3-key process sync, `different_settings_to_system` registration, `M900 K0.035` (`0.4 mm`) / `M900 K0.024` (`0.6 mm`) in `filament_start_gcode`, `Spiral Lift 0.4 mm`, `Aux Fan = 0%` on PETG.
   - `--dual` automatically populates a 2-filament array (primary + incompatible breakaway interface slot `#2`, `support_filament="0"`, `support_interface_filament="2"`, `support_top_z_distance="0"`, `flush_volumes_matrix=["0","750","750","0"]`).
4. **Headless CLI `--slice 0` + Deep G-Code Audit (`gcode_inspector.py`)**:
   - Confirms `return_code == 0`, empty `warning_message`, extracts exact filament grams & minutes, and audits the actual `.gcode` for `M900 K...`, `Aux Fan == 0` on PETG, filament swaps, short layers (`< 5 s`), and long bridges (`> 25 mm`).
   - Strips forbidden UI characters `<>:/\|?*"` from `<metadata key="plater_name">`.
