🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# Bambu Lab P1S — Multi-Agent 3D Engineering, Blender & Slicing Studio

Autonomous multi-agent pipeline connecting **AI agents**, **parametric CAD (`build123d`)**, **in-process `manifold3d` + headless Blender 5.2**, **local ComfyUI 3D**, **DFM cavity auditing**, and **CLI-verified Bambu Studio `2.9.2` slicing** tuned for **Bambu Lab P1S + Textured PEI** (default, with optional `--printer x2d` and `--slicer orca` support).

> **Calibrated P1S Profiles & Guides:**
> - **Bambu Studio 2.9.2 `Q12` Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 mm`):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **DeepLee & ELEGOO Complete Guide (Rapid PETG Black/White, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **DeepLee / ELEGOO Rapid PETG 4-Nozzle Matrix:** [`deeplee_rapid_black_petg/README.md`](deeplee_rapid_black_petg/README.md)

---

## How the Pipeline Works

```
Prompt / Spec / Photo
   │
   ├─► Parametric CAD (build123d) or AI 3D (ComfyUI Trellis 2 / Hunyuan3D 2.1)
   │
   ├─► 2D Visual Gate & DFM Audit (Z-slice cavity check, manifold, overhangs & wall multiples)
   │
   ├─► Mesh Healing & Visual QA (manifold3d / Blender 5.2 MANIFOLD surgical-heal + 6-view cutaway sheet)
   │
   ├─► Bambu Studio 2.9.2 CLI Slicing + Deep G-Code Audit & Safe Post-Processing
   │
   └─► Ready-to-Print .3mf + 6-View QA Preview Sheet (works 100% offline — no printer telemetry required)
```

## Core Capabilities

1. **Multi-Agent Engineering Rules ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Specialized agents (`cad_engineer`, `blender_sculptor`, `ai_3d_generator`, `visual_inspector`, `print_slicer`, `printer_telemetry`) enforce printability rules, nozzle wall multiples (`0.42 / 0.62 mm`), cavity-subtracted-last CAD, and pre-slice verification gates.

2. **Fast `manifold3d` + Blender 5.2 Mesh Sync & Visual QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Cavity-safe `surgical-heal` using fast in-process `manifold3d` with Blender 5.2 `MANIFOLD` / `EXACT` fallback (repairs non-manifold seams without voxel-destroying sharp CAD faces or threads), planar `Z = 0` bed-cutting, hollowing, and decimation.
   - Automated 2D cross-section blueprints (Visual Gate) and 6-view studio QA sheets with axial cavity cutaways, P1S `18 × 28 mm` cutter-zone bed overlays, and calibrated overhang heatmaps.

3. **Parametric CAD, Assemblies & Local AI 3D ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/comfy_3d_client.py`](scripts/comfy_3d_client.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Analytic `build123d` modeling with cavity-subtracted-last ordering, support-free horizontal Teardrop bores, brass heat-set insert pockets, Gridfinity bins, openGrid tiles/snaps, butterfly dovetail splits (`> 256 mm`), B-rep collision & CoG tipping audits (`verify_assembly`), cutter-safe plate nesting, and ArUco photo-to-CAD rectification.
   - Local ComfyUI 3D client (`Trellis 2`, `Hunyuan3D 2.1`, GeometryPack manifold polish, and relief heightmaps) feeding directly into the same DFM and QA gate.

4. **DFM Cavity Guard & Bambu Studio `2.9.2` CLI Slicing ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Layer-by-layer Z cross-section scanning via `shapely` catches plugged internal bores, trapped voids, unmerged shells, overhangs, and sub-nozzle walls (`0.2 / 0.4 / 0.6 / 0.8 mm`) and enforces `support_on_build_plate_only = 1` on hollow geometry.
   - Injects a verified **Bambu Studio `02.09.02.65`** C++ JSON schema (`str` scalars / `list[str]` arrays): calibrated P1S profiles (`Aux Fan = 0%` on PETG/ASA/TPU, calibrated exhaust PWM, explicit `M900` Pressure Advance), `consistent_surface` cooling slowdown, support interface ironing (`--support-ironing`), native counterbore bridging (`--counterbore-bridging`), procedural fuzzy skin (`perlin`, `voronoi`), `--alternate-extra-wall`, `--scarf-seam`, `--ironing`, and `--dual` PLA/PETG breakaway interfaces.
   - Every `.3mf` is verified via headless `bambu-studio.exe --slice 0` (or optional `--slicer orca --z-contouring` with OrcaSlicer `2.5+`) and audited by `gcode_inspector.py`; `gcode_postprocess.py` adds arc-safe `brick-layers` (+ `--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause`, and `fuzzy-band` with atomic UPPERCASE `.md5` checksum updates.

5. **Optional Local Printer & Spool Utilities ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Strictly optional offline-safe tools (no credentials, IPs, spools, or telemetry are ever stored in this repository — configure locally in git-ignored `.env` and `profiles/spools.json` only if needed). Includes `.3mf` plate inspection, confirmation-gated LAN actions, PLA-safe drying guards, and file-locked non-RFID spool weight budgeting.

---

## Quick Start (Offline — Current P1S Settings, No Printer Connection Needed)

1. Create an isolated Python 3.11+ virtual environment and install dependencies:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. Optionally copy `.env.example` to `.env` if your Blender / Bambu Studio / OrcaSlicer executables live in non-default locations (printer LAN credentials are optional and not needed for CAD/DFM/slicing).
3. Run the P1S pipeline from the repository root:

```powershell
# Run DFM & cavity audit on the reference parametric bracket
.venv\Scripts\python.exe scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Cavity-safe manifold3d / Blender MANIFOLD heal & 6-view QA sheet
.venv\Scripts\python.exe scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
.venv\Scripts\python.exe scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# Build & CLI-verify a P1S .3mf with current calibrated DeepLee/ELEGOO Rapid PETG settings (0.4 mm or 0.6 mm)
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --scarf-seam contour

# Optional: OrcaSlicer 2.5+ backend or G-code post-processing
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --slicer orca --z-contouring
.venv\Scripts\python.exe scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill

# Run full automated test suite (36 tests incl. real headless Bambu Studio CLI slicing)
.venv\Scripts\python.exe -m pytest -v
```

---

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `.agents/` | Agent definitions, printability/hardware rules, and workflow skills |
| `scripts/` | Parametric CAD & assemblies (`cad_core`, `assembly_core`), DFM validator, `manifold3d`/Blender 5.2 mesh & QA tools, Bambu Studio `2.9.2` project builder (`printer_profiles`, `bambu_project_builder`), G-code inspector/post-processor, ComfyUI 3D client, and optional LAN/spool utilities |
| `profiles/` | Calibrated P1S filament presets (`petg_rapid_black_bs29_v2.json`, `deeplee_petg_rapid.json`, `deeplee_petg_rapid_white.json`, `black_petg_hf_calibrated.json`, `deeplee_pla_plus_rapid.json`, `elegoo_pla_matte.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`), `DEEPLEE_ELEGOO_GUIDE.md`, BS `02.09.02.65` base schemas (`p1s` & optional `x2d`), and sanitized `spools.example.json` |
| `deeplee_rapid_black_petg/` | Bilingual 4-nozzle (`0.2 / 0.4 / 0.6 / 0.8 mm`) calibration reference for DeepLee / ELEGOO Rapid PETG Black |
| `models/` | Reference parametric sample (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Automated `pytest` verification suite (`36` tests across 5 modules) |
