🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# Bambu Lab P1S — 3D Engineering, DFM & Slicing Pipeline

Parametric CAD (`build123d` + `bd_warehouse`), cavity-aware DFM validation (`dfm_validator.py`), cavity-safe Blender `MANIFOLD` mesh healing, CLI-verified **Bambu Studio `2.9.2`** `.3mf` slicing, G-code post-processing, local ComfyUI 3D synthesis (`Trellis 2` / `Hunyuan3D 2.1`), and LAN telemetry/control for **Bambu Lab P1S + AMS / AMS 2 Pro** (compatible alongside Bambu Handy and OrcaSlicer `2.5+`).

> **Profiles & Guides:**
> - **Updated BS 2.9.2 Rapid PETG Profile (What, How & Why):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **DeepLee / ELEGOO Rapid PETG 4-Nozzle Guide (`0.2 / 0.4 / 0.6 / 0.8 mm`):** [`deeplee_rapid_black_petg/README.md`](deeplee_rapid_black_petg/README.md)
> - **AMS 2 Pro Remote Drying Reference:** [`ams_drying/README.md`](ams_drying/README.md)

---

## Core Modules

1. **Parametric CAD & Assemblies ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Analytic `build123d` solids with cavity-subtracted-last ordering, support-free `Teardrop` holes, sacrificial counterbores, heat-set insert pockets, embedded magnet/nut cavities (`--pause-at-z`), snap-fits, and print-in-place `45°` conical hinges.
   - Multi-part `verify_assembly` (B-rep collision + `cKDTree` clearance + CoG tipping margin), `> 256 mm` butterfly dovetail splitting, `Gridfinity` / `openGrid` generators, 2D bed nesting avoiding the `18 × 28 mm` cutter zone, and ArUco perspective-rectified photo-to-CAD blueprints.

2. **DFM Audit, Mesh Repair & Visual QA ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py))**
   - Layer-by-layer Z cross-section scanning via `shapely` catches plugged cavities, trapped voids, unmerged shells, and sub-nozzle walls (`0.42 mm` / `0.62 mm` multiples); enforces `support_on_build_plate_only = 1` on hollow parts.
   - Non-destructive Blender `MANIFOLD` `surgical-heal` preserves sharp CAD faces and threads; `render_2d_blueprint.py` and `render_visual_qa.py` generate 2D cutaways and 6-view QA sheets.

3. **Bambu Studio `2.9.2` CLI Slicing & G-Code Audit ([`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py))**
   - Strict Bambu C++ JSON schema (`02.09.02.65`, `str` scalars / `list[str]` arrays) covering `0.2 / 0.4 / 0.6 / 0.8 mm` nozzles, `consistent_surface` cooling slowdown, support interface ironing (`--support-ironing`), native counterbore hole bridging (`--counterbore-bridging partiallybridge|sacrificiallayer`), procedural fuzzy skin (`perlin`, `voronoi`, `billow`, `ridgedmulti`, `ripple`), `--alternate-extra-wall`, `seam_placement_away_from_overhangs`, `--scarf-seam`, `--ironing`, `--dual` PLA/PETG zero-gap breakaway interface, explicit `M900 K...` PA injection, `Aux Fan = 0%` enforcement on PETG, and native AMS 2 Pro drying metadata.
   - Verifies every build via headless `bambu-studio.exe --slice 0` and audits emitted G-code (`M900`, `M106 P2`, cutter zone, swaps, pauses, short layers, bridges).

4. **G-Code Post-Processing ([`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Operates on raw `.gcode` or `.gcode.3mf` (recalculating `Metadata/plate_*.gcode.md5`):
     - `brick-layers` (+ optional `--sine-infill`) — interlocking half-layer inner perimeters and sine-wave sparse infill for Z-axis shear strength.
     - `zaa` — sub-layer Z Anti-Aliasing on shallow slopes to reduce stair-stepping.
     - `non-planar-ironing` — collision-checked, low-flow contour ironing for gently sloped top surfaces.
     - `layer-rescue` — XY-only (`G28 X Y`) print recovery from measured Z height.
     - `inject-pause` (`M400 U1`) and Z-bounded `fuzzy-band`.

5. **P1S LAN Telemetry, Spool Ledger & Offline Vision Guard ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Local MQTT (8883) & Implicit FTPS (990): AMS slot & humidity status (`5 = Grade A .. 1 = Grade E`), TLS/RTSP camera snapshots, `inspect-3mf`, nozzle-guarded `preflight`, confirmation-gated `start-print`, `skip` (`skip_objects`), and AMS 2 Pro drying (`dry` / `dry-stop`).
   - Closed-loop `watch`: monitors HMS alerts, pauses, PEI cool-down (`< 40 °C`), runs optional local offline spaghetti/detachment detection (`--spaghetti-watch`, OpenCV or custom ONNX model), auto-deducts full or proportional filament grams from `spool_ledger.py`, and logs jobs to local print history.
   - `spool_ledger.py` supports non-RFID multi-plate weight budgeting, reserve spools, print history, and `OpenTag3D` NFC JSON import/export.

---

## Setup & Usage

1. Copy `.env.example` to `.env` and fill in your local printer credentials (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`) and tool paths (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, optional `ORCA_SLICER_EXE` / `COMFYUI_*`).
2. Run commands from the repository root:

```powershell
# Inspect live AMS spools, PA calibration status, and humidity grade
python scripts/bambu_p1s_client.py status

# Run DFM & cavity audit
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Slice & CLI-verify a .3mf with the Bambu Studio 2.9.2 Rapid PETG profile
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 1 --scarf-seam contour

# G-code post-processing (BrickLayers + Sine Infill, ZAA, Non-Planar Ironing, Layer Rescue)
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill
python scripts/gcode_postprocess.py zaa output/part.gcode.3mf
python scripts/gcode_postprocess.py non-planar-ironing output/part.gcode.3mf
python scripts/gcode_postprocess.py layer-rescue output/part.gcode.3mf --resume-z 12.4

# Closed-loop watch with local offline failure detection & automatic spool deduction
python scripts/bambu_p1s_client.py watch --file output/part.gcode.3mf --ams-mapping 0 --snapshot-first-layer --spaghetti-watch

# Run automated regression & headless Bambu Studio CLI test suite
pytest -v tests/test_studio_pipeline.py
```

---

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `scripts/` | Parametric CAD, assembly, DFM, Blender repair, Bambu Studio `2.9.2` builder, G-code post-processor/inspector, calibration, ComfyUI 3D client, P1S LAN client, and spool ledger |
| `profiles/` | Calibrated filament presets (including `petg_rapid_black_bs29_v2.json` and `deeplee_petg_rapid.json`), Bambu Studio `02.09.02.65` P1S base schema, and `spools.example.json` |
| `deeplee_rapid_black_petg/` | Bilingual 4-nozzle (`0.2 / 0.4 / 0.6 / 0.8 mm`) calibration reference for DeepLee / ELEGOO Rapid PETG Black |
| `ams_drying/` | AMS 2 Pro remote drying MQTT protocol and preset reference |
| `models/` | Reference parametric sample (`demo_p1s_mounting_bracket`) |
| `tests/` | Automated `pytest` verification suite (`test_studio_pipeline.py`) |
| `.agents/` | Agent roles, printability/hardware rules, skills, and ComfyUI workflow templates |
