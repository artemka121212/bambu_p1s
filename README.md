🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# Bambu Lab P1S & X2D — AI 3D Printing & Engineering Agent

Turn any AI coding assistant (**Claude Code**, **OpenAI Codex**, **Cursor**, or **Antigravity**) into an autonomous 3D printing engineer for **Bambu Lab P1S** and **Bambu Lab X2D**.

Describe a part in plain language — or drop an existing `.stl`, `.step`, or `.3mf` into `work/` — and the agent will design or repair the geometry, check it for 3D-printing traps (plugged holes, thin walls, overhangs), render a visual preview for your approval, and slice a verified, ready-to-print `.3mf` file in Bambu Studio.

**100% offline & private:** zero printer credentials, zero telemetry, zero cloud accounts required.

---

## Get Started in 3 Steps

### 1. Download the repository
```bash
git clone https://github.com/artemka121212/bambu_p1s.git
cd bambu_p1s
```

### 2. Open the folder in your AI assistant and run 1-prompt setup
Open this folder in **Claude Code**, **OpenAI Codex**, **Cursor**, or **Antigravity** and type:

> *"Set up this Bambu 3D agent on my computer."*

The agent automatically reads [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md), runs [`scripts/setup_doctor.py`](scripts/setup_doctor.py) (zero dependencies), checks your PC for **Python 3.11+**, **Git**, **Bambu Studio `2.9.2+`**, **Blender `5.2+`**, and optional **OrcaSlicer `2.5+`**, offers to install anything missing, and verifies everything with automated tests.

### 3. Tell the agent what you want to print
Just chat normally — or drop files into `work/` and ask the agent to process them:

| What you want | Example prompt to type |
| :--- | :--- |
| **Design a new part** | *"Design a wall mount for a 140 × 35 mm router with M4 screw holes. Show me a 2D preview first, then slice it for my P1S in PLA."* |
| **Fix & slice a downloaded STL** | *"Repair `work/part.stl`, check if any holes or walls are too thin for a 0.4 mm nozzle, and build a ready-to-print `.3mf` in PETG."* |
| **Make an organizer** | *"Create a 2×3 Gridfinity bin with 3 compartments and rounded bottoms, then slice it for P1S 0.6 mm nozzle."* |
| **Split an oversized model** | *"My part in `work/shelf.stl` is 320 mm wide. Split it with interlocking dovetail joints so it fits on a P1S bed and slice the plates."* |
| **Reverse-engineer a real object** | *"Generate an ArUco calibration sheet so I can photograph my broken bracket and turn it into a CAD part."* |
| **Dual-nozzle breakaway supports (X2D)** | *"Slice `work/overhang_part.step` for Bambu X2D in PETG with PLA breakaway support interfaces (`--dual`)."* |

---

## Where Your Files Go

- **`work/`** — Drop your input `.stl`, `.step`, `.3mf`, or reference photos here.
- **`output/`** — Pick up your finished, slice-verified `.3mf` files and 6-view preview images (`output/renders/`).
- **`projects/`** — Automatic per-project scratchpad where the agent keeps intermediate CAD scripts and drafts (git-ignored).

---

## What the Agent Does Under the Hood

```
Your Prompt or File in work/
   │
   ├─► Parametric CAD & Assemblies (build123d, threads, Gridfinity, openGrid, ArUco photo-to-CAD)
   │
   ├─► 2D Blueprint & DFM Audit (checks manifold, Z-slice cavities, wall multiples, overhangs & bed fit)
   │
   ├─► Mesh Repair & 6-View Visual QA (fast manifold3d / Blender 5.2 surgical heal + cutaway renders)
   │
   ├─► Bambu Studio 2.9.2 CLI Slicing (P1S & X2D) + G-Code Safety Audit & Optional Post-Processing
   │
   └─► Ready-to-Print .3mf + Visual QA Sheet in output/
```

- **Four specialized agent roles ([`.agents/`](.agents/)):** `cad_engineer`, `blender_sculptor`, `visual_inspector`, and `print_slicer` enforce watertight geometry, cavity-subtracted-last CAD, nozzle-accurate wall multiples (`0.42 / 0.62 mm`), and pre-slice verification gates.
- **Bambu Lab P1S & X2D support:** Targets **P1S** by default (`256 × 256 × 250 mm` usable Z, `18 × 28 mm` cutter keep-out) and supports **X2D** (`--printer x2d`, `256 × 256 × 260 mm` single / `235.5 × 256 × 256 mm` dual-nozzle common zone, zero-purge `--dual` breakaway supports, `65 °C` active chamber).
- **Verified Bambu Studio `2.9.2` & OrcaSlicer `2.5+` slicing:** Every `.3mf` is sliced headlessly (`--slice 0`) and audited by `gcode_inspector.py` for nozzle/temp/fan/PA/flush safety; optional `gcode_postprocess.py` adds arc-safe `brick-layers` (`--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause`, and `fuzzy-band`.

---

## Included Filament Profiles (Optional Reference)

Works out of the box with standard **Bambu PLA** and **Bambu PETG** profiles, plus optional ready-made JSON presets for common third-party filaments (PLA+, PLA Matte, Rapid PETG, PETG Pro, ASA/ABS, TPU 95A). You can edit or add your own presets anytime in [`profiles/`](profiles/):

- **Profile catalog & Bambu Studio 2.9.2 schema notes:** [`profiles/README.md`](profiles/README.md)
- **Third-party filament guide (DeepLee & ELEGOO):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
- **4-nozzle Rapid PETG calibration notes:** [`deeplee_rapid_black_petg/README.md`](deeplee_rapid_black_petg/README.md)

---

## For Power Users (Manual Setup & CLI)

### Manual Setup
```bash
# 1. Check prerequisites (Python 3.11+, Git, Bambu Studio, Blender, optional OrcaSlicer)
python scripts/setup_doctor.py

# 2. Auto-create .venv, install requirements.txt, and write detected tool paths to .env
python scripts/setup_doctor.py --install-python-env

# 3. Optional: install missing desktop apps via winget (Windows) or brew (macOS)
python scripts/setup_doctor.py --install-missing-apps --confirm-install
```

### Direct CLI Examples
```bash
# Audit geometry & internal cavities on the included sample bracket
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Cavity-safe mesh heal & 6-view visual QA sheet
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# Build & CLI-verify a P1S .3mf (PLA or PETG, 0.4 mm or 0.6 mm)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material bambu_pla --nozzle 0.4 --mode precision
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material bambu_petg --nozzle 0.6 --mode mechanical

# Build & CLI-verify an X2D dual-nozzle breakaway project
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material bambu_petg --dual

# Run the full offline test suite (62 tests incl. headless Bambu Studio CLI slicing)
pytest -v
```

### Repository Layout

| Path | Contents |
| :--- | :--- |
| `AGENTS.md`, `CLAUDE.md` | Agent instructions and 1-prompt onboarding flow |
| `.agents/` | Specialized agent roles (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`), rules, and skills |
| `scripts/` | Setup doctor, CAD/assembly helpers, DFM validator, `manifold3d`/Blender 5.2 mesh & QA tools, Bambu Studio `2.9.2` builder, and G-code inspector/post-processor |
| `profiles/` | Bambu Studio `02.09.02.65` P1S & X2D base schemas and optional filament presets |
| `models/` | Reference parametric sample (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Automated `pytest` verification suite (`62` offline tests across 5 modules) |
