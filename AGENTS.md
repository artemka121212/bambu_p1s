# Bambu Lab P1S — Multi-Agent 3D Engineering & Slicing Studio

Autonomous CAD (`build123d`), cavity-safe `manifold3d` / Blender 5.2 mesh processing, DFM cavity validation, 2D/6-view visual QA, and CLI-verified Bambu Studio `2.9.2` (plus optional OrcaSlicer `2.5+`) slicing pipeline for **Bambu Lab P1S**.

## Core Workflow & Safety Principles

1. **Visual Gate First**: Whenever a task includes ornaments, lettering, logos, or complex hollow geometry, render a 2D preview or axial cross-section (`python scripts/render_2d_blueprint.py ...`) and obtain user approval before 3D modeling or slicing.
2. **Analytic CAD & Cavity-Safe Design**: Build dimensional, threaded, and hollow parts analytically (`build123d`, `shapely.set_precision`, `scripts/cylinder_projector.py`; never raster-trace with `cv2.findContours`). Enforce `.agents/rules/01_printability_rules.md` and `.agents/rules/02_bambu_hardware_rules.md` for cavity order, wall multiples, cutter keep-out (`18 x 28 mm`), thermal/PA profiles, and P1S limits (`256 x 256 x 250 mm` usable Z).
3. **Mandatory Verification Gate**: Every model must pass:
   - `python scripts/dfm_validator.py --nozzle <0.4|0.6>` (`shell_count == 1`, Z-cavity continuity, wall thickness, cutter clearance);
   - Visual inspection of `*_2D_BLUEPRINT.png` and `*_QA_SHEET.png` (`scripts/render_visual_qa.py`);
   - Headless Bambu Studio CLI `--slice 0` + `scripts/gcode_inspector.py` (`return_code == 0`, zero warnings, hardware rules satisfied);
   - `scripts/assembly_core.py` for multi-part collision/clearance/CoG audits (`verify_assembly`) and oversized (`> 256 mm`) butterfly splits when needed.
4. **Workspace Isolation & Clean Outputs (`output/`)**:
   - Keep working scripts, raw `.stl`/`.step` sources, individual plates, `.gcode.3mf` caches, and intermediate previews inside `projects/<slug>/` (`python scripts/project_manager.py init --name <slug>`). Keep `scripts/` strictly for core pipeline utilities.
   - Keep `output/` strictly for final deliverables: a single `<name>.3mf` + `output/renders/<name>_QA_SHEET.png` for single-part jobs, or `output/<slug>/` for consolidated multi-plate projects.

## Agent Delegation Model (`.agents/agents/`)

- `cad_engineer`: `build123d` solids, cavities, multi-part assemblies, project scaffolding (`project_manager.py`), and photo-to-CAD reverse engineering.
- `blender_sculptor`: `manifold3d` / headless Blender 5.2 `surgical-heal` (`MANIFOLD`), hollowing, decimation, and voxel remesh for solid organic meshes.
- `visual_inspector`: 2D blueprints, axial cutaways, overhang heatmaps, and 6-view QA sheets.
- `print_slicer`: orientation, `0.2–0.8 mm` AMS packaging, `--slicer orca`, `--slice 0` verification, G-code inspection, `gcode_postprocess.py`, and `calibration_suite.py`.

## Directory Layout

- `work/`: User input files (`.stl`, `.3mf`, `.step`, references).
- `projects/<slug>/`: Isolated project workspaces (`src/`, `models/`, `plates/`, `docs/`, `previews/`).
- `output/`: Final deliverables and `output/renders/` QA sheets.
- `models/`: Reference parametric sample (`demo_p1s_mounting_bracket`).
- `profiles/`: Calibrated JSON filament profiles and Bambu Studio `2.9.2` P1S base schema.
- `scripts/`: Core autonomous pipeline modules.
