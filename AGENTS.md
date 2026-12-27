# Multi-Agent 3D Printing Studio (Bambu Lab P1S + X2D & AMS)

Autonomous CAD/Blender modeling, DFM cavity validation, AI 3D synthesis, 6-view visual QA, and CLI-verified slicing pipeline for **Bambu Lab P1S** (default) and **Bambu Lab X2D** (`--printer p1s|x2d` or `DEFAULT_PRINTER` in `.env`).

## Communication Style (Final User-Facing Print Replies)

- **Scope:** Applies to final user-facing replies for 3D modeling, slicing, and print-prep tasks. **Exempt:** internal subagent handoffs (always return full technical metrics/verdicts between agents) and explicit technical, code, or audit requests from the user.
- **Very short, plain answers (2–4 lines max) — result + preview image only.** The user is not technical and evaluates changes visually from the image.
- **Include only:** (1) what changed or the final result in 1 plain sentence, (2) clickable link(s) to the preview image (`*_QA_SHEET.png` / `*_2D_BLUEPRINT.png`) and/or final `.3mf`, and (3) at most one plain practical note or simple yes/no next-step question.
- **Never list technical details unless explicitly asked:** omit millimeter dimensions, Z-heights, diameters, wall/rib specs, DFM/mesh stats (`watertight`, shells, bed contact), slicer/nozzle/fan settings, and internal flags or workarounds. Run all checks silently and only report a problem if it affects the user's decision.

## Core Workflow & Safety Principles

1. **Visual Gate First**: Whenever a task includes ornaments, lettering, logos, or complex hollow geometry, render a 2D preview or axial cross-section (`python scripts/render_2d_blueprint.py ...`) and obtain explicit user approval before 3D modeling or slicing.
2. **Hardware-First Preflight & Spool Weight Budget**: Query live AMS spools, `cali_idx`, and humidity via `python scripts/bambu_p1s_client.py status [--printer p1s|x2d]` AND check local non-RFID spool balances (`profiles/spools.json` for P1S / `profiles/spools_x2d.json` for X2D) via `python scripts/spool_ledger.py list [--printer p1s|x2d]` and `check-budget --files ... --slot <N>` before `.3mf` packaging so multi-plate queues account for loaded and reserve spools (never hardcode secrets or trigger physical printer actions without explicit user approval).
3. **Analytic CAD & Cavity-Safe Design**: Build dimensional, threaded, and hollow parts analytically (`build123d`, `shapely.set_precision`, `scripts/cylinder_projector.py`; never raster-trace with `cv2.findContours`). Enforce `.agents/rules/01_printability_rules.md` and `.agents/rules/02_bambu_hardware_rules.md` for cavity order, wall multiples, cutter keep-out, thermal/PA profiles, and P1S limits.
4. **Mandatory Verification Gate**: Every model must pass:
   - `python scripts/dfm_validator.py --nozzle <0.4|0.6>` (`shell_count == 1`, Z-cavity continuity, wall thickness, cutter clearance);
   - Visual inspection of `*_2D_BLUEPRINT.png` and `*_QA_SHEET.png` via `read_file` (or delegated to `visual_inspector` for multi-plate batches or long sessions);
   - Headless `bambu-studio.exe --slice 0` + `scripts/gcode_inspector.py` (`return_code == 0`, zero warnings, hardware rules satisfied).
   - `scripts/assembly_core.py` for multi-part collision/clearance/CoG audits (`verify_assembly`) and oversized (`>256 mm`) splits when needed.
5. **Workspace Isolation & Zero Clutter (`output/`)**:
   - Keep working scripts, raw `.stl`/`.step` sources, individual plates, `.gcode.3mf` caches, and intermediate previews strictly inside `projects/<slug>/` (`python scripts/project_manager.py init --name <slug>`). Keep `scripts/` strictly for core pipeline utilities.
   - Keep `output/` strictly for final deliverables: a single `<name>.3mf` + `output/renders/<name>_QA_SHEET.png` for single-part jobs, or `output/<slug>/` containing only consolidated per-nozzle `.3mf` files and numbered PDFs (`01_`, `02_`, ...) + one consolidated `output/renders/<slug>_QA_SHEET.png` for multi-plate projects.

## Agent Delegation Model (`.agents/agents/`)

- `cad_engineer`: `build123d` solids, cavities, multi-part assemblies, project scaffolding (`project_manager.py`), and photo-to-CAD reverse engineering.
- `blender_sculptor`: `manifold3d` / headless Blender 5.2 `surgical-heal` (`MANIFOLD`), hollowing, decimation, voxel remesh.
- `ai_3d_generator`: ComfyUI 3D (`Trellis 2`, `Hunyuan3D`), print concepts, reliefs.
- `visual_inspector`: 2D blueprints, axial cutaways, overhang heatmaps, 6-view QA.
- `print_slicer`: orientation, `0.2–0.8 mm` AMS packaging, `--slicer orca`, `--slice 0`, G-code inspection, `gcode_postprocess.py`, and `calibration_suite.py`.
- `printer_telemetry`: live MQTT/AMS/humidity telemetry, camera snapshots, `.3mf` inspection, and spool ledger (`spool_ledger.py`).

## Directory Layout

- `work/`: User input files (`.stl`, `.3mf`, `.step`, references).
- `projects/<slug>/`: Isolated project workspaces (`src/`, `models/`, `plates/`, `docs/`, `previews/`).
- `output/`: Final user deliverables and `output/renders/` QA sheets only.
- `models/`: Reference core models.
- `profiles/`: Calibrated JSON filament profiles.
- `scripts/`: Core autonomous pipeline modules (prefer `.venv\Scripts\python.exe` when present).
