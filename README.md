🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# Bambu Lab P1S / X2D — Multi-Agent 3D Engineering, Blender & Slicing Studio

Multi-agent workflow connecting **AI agents**, **parametric CAD (`build123d`)**, **headless Blender 5.2**, **local ComfyUI 3D**, **DFM cavity auditing**, and **CLI-verified Bambu Studio `2.9.2` slicing** for **Bambu Lab P1S + AMS** (default) and **Bambu Lab X2D** (`--printer p1s|x2d`, built to work alongside Bambu Handy and OrcaSlicer `2.5+`).

> **Calibrated Profiles & Technical Notes:**
> - **Updated BS 2.9.2 Rapid PETG Profile (What, How & Why):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **DeepLee & ELEGOO Complete Field Guide (PETG, PETG Pro, PLA+, Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **DeepLee / ELEGOO Rapid PETG (`0.2 / 0.4 / 0.6 / 0.8 mm`):** [`deeplee_rapid_black_petg/README.md`](deeplee_rapid_black_petg/README.md)

---

## How the Pipeline Works

```
Prompt / Spec / Photo
   │
   ├─► Parametric CAD (build123d) or AI 3D (ComfyUI Trellis 2 / Hunyuan3D 2.1)
   │
   ├─► 2D Visual Gate & DFM Audit (Z-slice cavity check, manifold & wall multiples)
   │
   ├─► Blender 5.2 Sync (MANIFOLD surgical-heal, bed-cut, 6-view & cutaway QA render)
   │
   ├─► Bambu Studio 2.9.2 CLI Slicing + G-Code Audit & Post-Processing
   │
   └─► Production .3mf + Live P1S Telemetry & Spool Tracking (Bambu Handy ready)
```

## Core Capabilities

1. **Multi-Agent Orchestration ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Specialized agents (`cad_engineer`, `blender_sculptor`, `ai_3d_generator`, `visual_inspector`, `print_slicer`, `printer_telemetry`) enforce printability rules, nozzle wall multiples, and mandatory pre-slice verification gates instead of blind mesh generation.

2. **Blender 5.2 & `manifold3d` Mesh Synchronization + Visual QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Cavity-safe `surgical-heal` using fast-path `manifold3d` with Blender 5.2 exact `MANIFOLD` boolean fallback (repairs non-manifold seams without voxel-destroying sharp CAD faces or threads), planar `Z = 0` bed-cutting, hollowing, and decimation.
   - Automated 2D cross-section blueprints (Visual Gate) and 6-view studio QA sheets with axial cavity cutaways and overhang heatmaps before slicing.

3. **Parametric CAD, Assemblies & Local AI 3D ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/comfy_3d_client.py`](scripts/comfy_3d_client.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Analytic `build123d` modeling with cavity-subtracted-last ordering, support-free horizontal bores, fastener/insert pockets, multi-part collision/clearance audits (`verify_assembly`), oversized part splitting (`> 256 mm`), cutter-safe plate nesting, and ArUco photo-to-CAD rectification.
   - Local ComfyUI orchestration (`Trellis 2`, `Hunyuan3D 2.1`, GeometryPack manifold polishing, CAD-to-sculpture refinement, and relief heightmaps) fed directly into the same DFM and Blender QA pipeline.

4. **DFM Cavity Guard & Bambu Studio `2.9.2` CLI Slicing ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Layer-by-layer Z cross-section scanning via `shapely` catches plugged internal bores, trapped voids, unmerged shells, and sub-nozzle walls (`0.4 / 0.6 mm`) and automatically enforces `support_on_build_plate_only = 1` on hollow geometry.
   - Injects a verified **Bambu Studio `02.09.02.65`** C++ JSON schema (`str` scalars / `list[str]` arrays): calibrated `0.2 / 0.4 / 0.6 / 0.8 mm` profiles, `consistent_surface` cooling slowdown, support interface ironing (`--support-ironing`), native counterbore bridging (`--counterbore-bridging`), procedural fuzzy skin (`perlin`, `voronoi`, etc.), `--alternate-extra-wall`, `--scarf-seam`, `--ironing`, `--dual` PLA/PETG breakaway interfaces, explicit `M900` Pressure Advance, and `Aux Fan = 0%` on PETG.
   - Every `.3mf` is verified via headless `bambu-studio.exe --slice 0` (or optional `--slicer orca --z-contouring` with OrcaSlicer `2.5+`) and audited by `gcode_inspector.py`; `gcode_postprocess.py` adds `brick-layers` (+ `--sine-infill`), `zaa` (Z Anti-Aliasing), `non-planar-ironing`, `layer-rescue`, `inject-pause`, and `fuzzy-band` with automatic UPPERCASE `.md5` checksum updates.

5. **P1S Telemetry, Offline Vision Check & Spool Ledger ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Read-only local MQTT/TLS status (multi-AMS + external `vt_tray`), AMS slots & humidity grade (`5 = Grade A .. 1 = Grade E`), chamber camera snapshots (`work/cam_checks/`), `.3mf` plate inspection, offline camera anomaly checking (`check-frame` / `watch --spaghetti-watch`), PLA-safe AMS drying guards, and file-locked non-RFID spool weight budgeting with `OpenTag3D` JSON import/export, optional `SPOOLMAN_URL` sync, and print history.

---

## Quick Start

1. Copy `.env.example` to `.env` and set your local P1S (`BAMBU_*`) and optional X2D (`BAMBU_X2D_*`, `DEFAULT_PRINTER=p1s`) credentials and tool paths (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, optional `ORCA_SLICER_EXE` / `COMFYUI_*`).
2. Run commands from the repository root:

```powershell
# Inspect live AMS spools, PA calibration status, and humidity grade
python scripts/bambu_p1s_client.py status

# Run DFM & cavity audit
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Cavity-safe MANIFOLD heal & 6-view QA sheet
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders/demo_QA_SHEET.png

# Slice & CLI-verify a .3mf with the Bambu Studio 2.9.2 Rapid PETG profile (P1S or X2D)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 1 --scarf-seam contour
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material petg_rapid_bs29 --dual
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material elegoo_asa_abs --chamber-temp 65

# Optional G-code post-processing (BrickLayers + Sine Infill, ZAA, Non-Planar Ironing, Layer Rescue)
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill
python scripts/gcode_postprocess.py zaa output/part.gcode.3mf
python scripts/gcode_postprocess.py non-planar-ironing output/part.gcode.3mf

# Run automated regression & headless Bambu Studio CLI test suite
pytest -v
```

---

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `.agents/` | Agent definitions, printability/hardware rules, and workflow skills |
| `scripts/` | Blender mesh tools & QA renderer, CAD/assembly core, DFM validator, Bambu Studio `2.9.2` project builder, G-code post-processor/inspector, ComfyUI 3D client, P1S telemetry client, and spool ledger |
| `profiles/` | Calibrated filament presets (`petg_rapid_black_bs29_v2.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`, PLA/PETG), `DEEPLEE_ELEGOO_GUIDE.md`, BS `02.09.02.65` P1S & X2D base schemas, and `spools.example.json` |
| `deeplee_rapid_black_petg/` | Bilingual 4-nozzle (`0.2 / 0.4 / 0.6 / 0.8 mm`) calibration reference for DeepLee / ELEGOO Rapid PETG Black |
| `models/` | Reference parametric sample (`demo_p1s_mounting_bracket`) |
| `tests/` | Automated `pytest` verification suite (`test_studio_pipeline.py`, `test_cad_dfm_blender.py`, `test_slicer_gcode_safety.py`, `test_printer_spool_cli.py`, `test_x2d_and_filaments.py`) |
