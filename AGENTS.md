# Multi-Agent 3D Printing Studio (Bambu Lab P1S + AMS)

Autonomous CAD/Blender modeling, DFM cavity validation, AI 3D synthesis, 6-view visual QA, and CLI-verified slicing pipeline for Bambu Lab P1S.

## Core Workflow & Safety Principles

1. **Visual Gate First**: Whenever a task includes ornaments, lettering, logos, or complex hollow geometry, render a 2D preview or axial cross-section (`python scripts/render_2d_blueprint.py ...`) and obtain explicit user approval before 3D modeling or slicing.
2. **Hardware-First Preflight, Spool Weight Budget & Confirmation Gates**: Query live AMS spools, `cali_idx`, and humidity via `python scripts/bambu_p1s_client.py status` AND check local non-RFID spool balances (`profiles/spools.json`) via `python scripts/spool_ledger.py list` and `check-budget --files ... --slot <N>` before `.3mf` packaging or SD upload so every multi-plate queue accounts for loaded + unloaded/staged reserve spools (never hardcode secrets or execute remote `start-print` / AMS drying without `--confirm-user-approved`).
3. **Analytic CAD & Cavity-Safe Design**: Build dimensional, threaded, and hollow parts analytically (`build123d`, `shapely.set_precision`, `scripts/cylinder_projector.py`; never raster-trace with `cv2.findContours`). Enforce `.agents/rules/01_printability_rules.md` and `.agents/rules/02_bambu_hardware_rules.md` for cavity order, wall multiples, cutter keep-out, thermal/PA profiles, and P1S limits.
4. **Mandatory Verification Gate**: Every model must pass:
   - `python scripts/dfm_validator.py --nozzle <0.4|0.6>` (`bodies == 1`, Z-cavity continuity, wall thickness, cutter clearance);
   - Visual inspection of `*_2D_BLUEPRINT.png` and `*_QA_SHEET.png` via `read_file` (or delegated to `visual_inspector` for multi-plate batches or long sessions);
   - Headless `bambu-studio.exe --slice 0` + `scripts/gcode_inspector.py` (`return_code == 0`, zero warnings, hardware rules satisfied).
   - `scripts/assembly_core.py` for multi-part collision/CoG audits (`verify_assembly`), `>256 mm` splits, and 5-minute Fit-Check Coupons (`create_fit_check_coupon`).
5. **Workspace Isolation & Zero Clutter (`output/`)**:
   - Keep working scripts, raw `.stl`/`.step` sources, individual plates, `.gcode.3mf` caches, and intermediate previews strictly inside `projects/<slug>/` (`python scripts/project_manager.py init --name <slug>`). Keep `scripts/` strictly for core pipeline utilities.
   - Keep `output/` strictly for final deliverables: a single `<name>.3mf` + `output/renders/<name>_QA_SHEET.png` for single-part jobs, or `output/<slug>/` containing only consolidated per-nozzle `.3mf` files and numbered PDFs (`01_`, `02_`, ...) + one consolidated `output/renders/<slug>_QA_SHEET.png` for multi-plate projects.

## Agent Delegation Model (`.agents/agents/`)

- `cad_engineer`: `build123d` solids, cavities, assemblies, reverse engineering, Fit-Check Coupons.
- `blender_sculptor`: headless Blender 5.2 `surgical-heal` (`MANIFOLD`), hollowing, decimation, voxel remesh.
- `ai_3d_generator`: ComfyUI 3D (`Trellis 2`, `Hunyuan3D`), print concepts, reliefs.
- `visual_inspector`: 2D blueprints, axial cutaways, overhang heatmaps, 6-view QA.
- `print_slicer`: orientation, AMS packaging, `--slice 0`, G-code inspection.
- `printer_telemetry`: live MQTT/AMS/humidity, RTSP camera, FTPS upload, gated print/dry.

## Directory Layout

- `work/`: User input files (`.stl`, `.3mf`, `.step`, references).
- `projects/<slug>/`: Isolated project workspaces (`src/`, `models/`, `plates/`, `docs/`, `previews/`).
- `output/`: Final user deliverables and `output/renders/` QA sheets only.
- `models/`: Reference core models.
- `profiles/`: Calibrated JSON filament profiles.
- `scripts/`: Core autonomous pipeline modules.
