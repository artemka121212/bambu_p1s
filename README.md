🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# 🖨️ Bambu Lab P1S Autonomous 3D Engineering & Slicing Studio

Autonomous 3D engineering, DFM cavity validation, and CLI-verified slicing pipeline for **Bambu Lab P1S + AMS** (`build123d`, `bd_warehouse`, `trimesh`, `shapely`, Blender 5.2, ComfyUI `Trellis 2` / `Hunyuan3D 2.1`, and headless Bambu Studio CLI).

> **Dedicated Guides & Profiles:**
> - **Black PETG Profile:** [DeepLee PETG Rapid Black (`0.2 / 0.4 / 0.6 / 0.8 mm`)](deeplee_rapid_black_petg/README.md)
> - **All Filament Presets:** [`profiles/README.md`](profiles/README.md)
> - **AMS 2 Pro Remote Drying:** [`ams_drying/README.md`](ams_drying/README.md)

---

## 🚀 Key Capabilities

1. **Parametric CAD & FDM Mechanisms ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py))**:
   - Analytic `build123d` solid modeling with `Keep-Out Cavity Subtracted Last`, horizontal support-free `Teardrop` bores, heat-set brass insert pockets, embedded magnet/captive-nut cavities (with layer-snapped `--pause-at-z`), flexural-strain-checked snap-fits, and print-in-place `45°` conical hinges.
   - Multi-part `verify_assembly` (3D B-rep collision + `cKDTree` clearance + CoG tipping margin), oversized part splitting (`> 256 mm` butterfly dovetails), `Gridfinity` & `openGrid` generators, and 2D `auto_nest_parts_on_plates` respecting the `18 × 28 mm` cutter exclusion zone.
2. **Deep DFM & Cavity Safety Guard ([`scripts/dfm_validator.py`](scripts/dfm_validator.py))**:
   - Layer-by-layer Z cross-section scanning via `shapely` detects plugged internal bores, trapped voids, unmerged shells, and walls thinner than nozzle multiples (`0.42 mm` / `0.62 mm`).
   - Separates external overhangs from internal cavity ceilings and automatically enforces `support_on_build_plate_only = 1`.
3. **Cavity-Safe Mesh Healing & 6-View Visual QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py))**:
   - `surgical-heal` repairs non-manifold meshes using Blender 5.2's exact `MANIFOLD` boolean solver without voxelization — preserving threads and sharp CAD faces.
   - Renders 2D cross-section blueprints (`render_2d_blueprint.py`) and 6-view studio QA sheets (including axial cavity cutaway and overhang heatmap).
4. **CLI-Verified `.3mf` Slicing & G-Code Post-Processing ([`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**:
   - Supports `0.2 / 0.4 / 0.6 / 0.8 mm` nozzles, calibrated PETG/PLA profiles (`Aux Fan = 0%`, explicit `M900 K...` PA injection), `--dual` PLA/PETG zero-gap breakaway interface, `--pause-at-z` (`M400 U1`), `--color-swap` multi-extruder `--assemble` Z-bands, `--scarf-seam`, `--ironing`, `--fuzzy-skin`, and `--ams-eco` (`long_retractions_when_cut`, `flush_into_infill`, luminance-aware flush matrix).
   - Verifies every build with real `bambu-studio.exe --slice 0` and deep G-code audit ([`scripts/gcode_inspector.py`](scripts/gcode_inspector.py)).
   - Post-processes `.gcode` / `.gcode.3mf` (updating `.md5`): `brick-layers` (+Z tensile strength), `layer-rescue` (XY-only `G28 X Y` recovery), `inject-pause`, and Z-bounded `fuzzy-band`.
5. **Live P1S LAN Control, `Skip Objects` & Calibration ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/calibration_suite.py`](scripts/calibration_suite.py))**:
   - Local MQTT (8883) & Implicit FTPS (990): live AMS spool & humidity monitoring (`5 = Grade A .. 1 = Grade E`), RTSP chamber camera snapshot, `inspect-3mf`, preflight material/humidity/weight verification, confirmation-gated `start-print`, `skip` (`skip_objects`), and `dry` / `dry-stop`.
   - 15-minute all-in-one calibration card (`calibration_suite.py`) and Beer-Lambert TD multi-color AMS filament painting (`relief_generator.py --ams-painting`).

---

## 🛠️ Quick Start & Essential Commands

1. Copy `.env.example` to `.env` and fill in your P1S LAN credentials (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`) and local tool paths (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, `COMFYUI_URL`).
2. Run commands from the repository root:

```powershell
# 1. Inspect live AMS spools & humidity (Index >= 3 / Grade A-C is safe for PETG)
python scripts/bambu_p1s_client.py status

# 2. Initialize an isolated project workspace (keeps output/ clean)
python scripts/project_manager.py init --name my_enclosure --type cad

# 3. Run DFM & cavity audit on a model
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# 4. Generate 2D cross-section blueprint (2D Visual Gate)
python scripts/render_2d_blueprint.py models/demo_p1s_mounting_bracket.step

# 5. Slice & verify a production .3mf with DeepLee PETG Rapid Black + Scarf Seam
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material deeplee_petg_rapid --nozzle 0.4 --mode mechanical --ams-slot 1 --scarf-seam contour

# 6. G-code post-processing (BrickLayers / Layer Rescue), calibration card & AMS painting
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf
python scripts/gcode_postprocess.py layer-rescue output/part.gcode.3mf --resume-z 12.4
python scripts/calibration_suite.py generate --out-dir projects/cal/models
python scripts/relief_generator.py art.png --ams-painting --width 120 --build-3mf output/art_painting.3mf
```

---

## 📁 Repository Structure

| Path | Purpose |
| :--- | :--- |
| `scripts/` | Core autonomous CAD, DFM, Blender healing, slicing, G-code post-processing, calibration, and P1S telemetry utilities |
| `profiles/` | Calibrated JSON filament presets (`DeepLee PETG Rapid Black`, `Black PETG-HF`, `PLA/PLA+`) and Bambu P1S schema |
| `deeplee_rapid_black_petg/` | Dedicated 4-nozzle (`0.2 / 0.4 / 0.6 / 0.8 mm`) calibration guide for **DeepLee PETG Rapid Black** |
| `ams_drying/` | Remote AMS 2 Pro filament drying reference (MQTT, presets, hardware checklist) |
| `models/` | Reference parametric CAD sample (`demo_p1s_mounting_bracket`) |
| `.agents/` | Specialized agent definitions, printability/hardware rules, and ComfyUI workflow templates |
