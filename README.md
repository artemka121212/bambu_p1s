🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# Bambu Lab P1S & X2D — AI 3D Engineering, CAD, Blender & Slicing Agent

A standalone, 100% offline **AI 3D printing agent toolkit** for **Bambu Lab P1S & X2D** connecting **parametric CAD (`build123d`)**, **DFM cavity auditing**, **in-process `manifold3d` + headless Blender 5.2 mesh healing & 6-view visual QA**, and **CLI-verified Bambu Studio `2.9.2` slicing** (plus optional OrcaSlicer `2.5+`).

Zero printer credentials, zero telemetry servers, and zero cloud dependencies — just clean CAD/mesh engineering, visual QA sheets, calibrated filament presets, and verified `.3mf` files ready to slice or print.

> **Calibrated Bambu Lab P1S Filament Profiles & Guides:**
> - **Bambu Studio 2.9.2 `Q12` Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 mm`):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **DeepLee & ELEGOO Field Guide (Rapid PETG Black/White, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **DeepLee / ELEGOO Rapid PETG 4-Nozzle Matrix:** [`deeplee_rapid_black_petg/README.md`](deeplee_rapid_black_petg/README.md)

---

## Pipeline Overview

```
Prompt / Spec / Photo
   │
   ├─► Parametric CAD & Assemblies (build123d, Gridfinity, openGrid, threads, ArUco reverse engineering)
   │
   ├─► 2D Visual Gate & DFM Audit (Z-slice cavity check, manifold, overhangs & nozzle wall multiples)
   │
   ├─► Mesh Healing & Visual QA (manifold3d / Blender 5.2 MANIFOLD surgical-heal + 6-view cutaway sheet)
   │
   ├─► Bambu Studio 2.9.2 CLI Slicing + Deep G-Code Audit & Safe Post-Processing
   │
   └─► Ready-to-Print P1S .3mf + 6-View QA Preview Sheet
```

## Core Capabilities

1. **Multi-Agent Engineering Rules ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Four focused agents (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`) and eight skills enforce watertight manifold topology, cavity-subtracted-last CAD, nozzle wall multiples (`0.42 / 0.62 mm`), and pre-slice verification gates.

2. **Parametric CAD, Assemblies & Reverse Engineering ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/calibration_suite.py`](scripts/calibration_suite.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Analytic `build123d` modeling with support-free horizontal Teardrop bores, brass heat-set insert pockets, Gridfinity bins, openGrid tiles/snaps, oversized butterfly dovetail splits (`> 256 mm`), B-rep collision & CoG tipping audits (`verify_assembly`), cutter-safe plate nesting, relief heightmaps, and ArUco photo-to-CAD rectification.

3. **Fast `manifold3d` + Blender 5.2 Healing & 6-View Visual QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Cavity-safe `surgical-heal` using fast in-process `manifold3d` with headless Blender 5.2 `MANIFOLD` / `EXACT` fallback (repairs non-manifold seams without voxel-destroying sharp CAD edges or screw threads), planar `Z = 0` bed-cutting, hollowing, and decimation.
   - Automated 2D cross-section blueprints (Visual Gate) and 6-view studio QA sheets with axial cavity cutaways, P1S `18 × 28 mm` cutter-zone overlays, and overhang heatmaps.

4. **DFM Cavity Guard & Bambu Studio `2.9.2` CLI Slicing ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Layer-by-layer Z cross-section scanning via `shapely` catches plugged internal bores, trapped voids, unmerged shells, overhangs, and sub-nozzle walls (`0.2 / 0.4 / 0.6 / 0.8 mm`), automatically enforcing `support_on_build_plate_only = 1` on hollow geometry.
   - Injects a verified **Bambu Studio `02.09.02.65`** C++ JSON schema (`str` scalars / `list[str]` arrays) for **P1S** (`--printer p1s`, default) and **X2D** (`--printer x2d`, dual-nozzle zero-purge `--dual` & `65 °C` active chamber): calibrated filament profiles (`Aux Fan = 0%` on PETG/ASA/TPU, calibrated exhaust PWM, explicit `M900` Pressure Advance), `consistent_surface` cooling slowdown, support interface ironing, native counterbore bridging, procedural fuzzy skin (`perlin`, `voronoi`), `--alternate-extra-wall`, `--scarf-seam`, `--ironing`, and `--dual` PLA/PETG breakaway support interfaces.
   - Verifies every `.3mf` via headless Bambu Studio `--slice 0` (or optional `--slicer orca --z-contouring` for OrcaSlicer `2.5+`) and audits the resulting G-code via `gcode_inspector.py`; `gcode_postprocess.py` provides arc-safe `brick-layers` (+ `--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause`, and `fuzzy-band` with atomic UPPERCASE `.md5` checksum updates.

---

## Quick Start

### Option A — 1-Prompt Setup with Any AI Coding Agent (Claude Code, Codex, Cursor, Antigravity)

Clone the repository, open it in **Claude Code**, **OpenAI Codex**, **Cursor**, or **Antigravity**, and tell the agent:

> *"Set up this Bambu P1S 3D agent on my computer."*

The agent automatically reads [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md), runs [`scripts/setup_doctor.py`](scripts/setup_doctor.py) (zero dependencies), checks your PC for **Python 3.11+ / `.venv`**, **Git**, **Bambu Studio `2.9.2+`**, **Blender `5.2+`**, optional **OrcaSlicer `2.5+`**, and optional MCP plugins (**Context7**, **Blender MCP**), and immediately offers to install any missing tools and verify the setup with `pytest`.

### Option B — Manual Setup

```bash
# 1. Check prerequisites (Python 3.11+, Git, Bambu Studio, Blender, optional OrcaSlicer & plugins)
python scripts/setup_doctor.py

# 2. Auto-create .venv, install requirements.txt, check deps, and auto-detect tool paths into .env
python scripts/setup_doctor.py --install-python-env

# (Optional: install missing desktop apps via winget/brew after reviewing the checklist)
python scripts/setup_doctor.py --install-missing-apps --confirm-install
```

### Run the P1S Pipeline

```bash
# 1. DFM & cavity audit on the reference parametric bracket
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# 2. Cavity-safe surgical heal & 6-view studio QA sheet
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# 3. Build & CLI-verify a P1S .3mf with calibrated Rapid PETG settings (0.4 mm or 0.6 mm)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --scarf-seam contour

# 4. Optional: OrcaSlicer 2.5+ backend or G-code post-processing
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --slicer orca --z-contouring
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill

# 5. Run the automated verification suite (includes headless Bambu Studio CLI slicing)
pytest -v
```

---

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `.agents/` | Agent definitions (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`), P1S printability/hardware rules, and workflow skills |
| `scripts/` | Setup doctor (`setup_doctor`), parametric CAD & assemblies (`cad_core`, `assembly_core`, `calibration_suite`, `relief_generator`, `reverse_engineer`, `cylinder_projector`), DFM validator, `manifold3d`/Blender 5.2 healing & QA renderer, Bambu Studio `2.9.2` project builder, and G-code inspector/post-processor |
| `profiles/` | Calibrated P1S / X2D filament presets (`petg_rapid_black_bs29_v2.json`, `deeplee_petg_rapid.json`, `deeplee_petg_rapid_white.json`, `black_petg_hf_calibrated.json`, `deeplee_pla_plus_rapid.json`, `elegoo_pla_matte.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`), `DEEPLEE_ELEGOO_GUIDE.md`, and BS `02.09.02.65` P1S & X2D base schemas |
| `deeplee_rapid_black_petg/` | Bilingual 4-nozzle (`0.2 / 0.4 / 0.6 / 0.8 mm`) calibration reference for DeepLee / ELEGOO Rapid PETG Black |
| `models/` | Reference parametric sample (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Automated `pytest` suite (`test_cad_dfm_blender.py`, `test_slicer_gcode_safety.py`, `test_studio_pipeline.py`, `test_x2d_and_filaments.py`, `test_audit_regressions.py`) |
