# `profiles/` — Calibrated Filament Presets & Bambu Lab P1S Base Schema

Machine-readable JSON presets for **Bambu Lab P1S** (`256 × 256 × 256 mm`, cutter exclusion `0..18 × 0..28 mm`, **Textured PEI Plate**). Injected into `.3mf` projects by [`scripts/bambu_project_builder.py`](../scripts/bambu_project_builder.py).

---

## Profile Catalog

| File | Preset / Material | Key Calibrated Parameters |
| :--- | :--- | :--- |
| **`black_petg_hf_calibrated.json`** | **Black PETG-HF Calibrated** (`bambu_petg_hf` / `black_petg_hf`) — primary structural & precision preset | Nozzle **`240 °C`** (all layers), Textured PEI **`75 °C`**, `Flow = 0.96`, `MVS = 22 mm³/s`, **`M900 K0.035`** (`0.4 mm`) / **`M900 K0.024`** (`0.6 mm`), retract `0.8 mm @ 35 mm/s`, `Spiral Lift 0.4 mm`, `reduce_infill_retraction = 0`, Part Fan `25–45%` (overhangs `100% @ >=10%`), **`Aux Fan = 0%`**, Exhaust `40%`, `xy_hole/contour_compensation = 0`, cool plate `< 40 °C` before removal. |
| **`bambu_petg_basic.json`** | **Bambu PETG HF / Basic (Calibrated)** | Synced with empirical P1S PETG-HF calibration (`240 °C`, Bed `75 °C`, `Flow = 0.96`, `K = 0.035 / 0.024`, Part Fan `25–45%`, **`Aux Fan = 0%`**). |
| **`deeplee_petg_rapid.json`** | **DeepLee PETG Rapid Black** ([Guide EN](../deeplee_rapid_black_petg/README.md) / [RU](../deeplee_rapid_black_petg/README.ru.md)) | Nozzle `238 / 240 / 240 / 245 °C` (`0.2 / 0.4 / 0.6 / 0.8 mm`), Bed `75 °C`, `Flow = 0.96` (`0.945` on `0.6 mm`), `K = 0.055 / 0.036 / 0.025 / 0.018`, `MVS = 1.8 / 20 / 19 / 22 mm³/s`, Part Fan `25–65%`, **`Aux Fan = 0%`**, `Slope Lift`. |
| **`deeplee_pla_plus.json`** | **DeepLee PLA+** | Nozzle `220 / 215 °C`, Bed `60 °C`, `Flow = 0.98`, `K = 0.022`, `MVS = 18 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%` (keep chamber `< 38 °C`). |
| **`bambu_pla_basic.json`** | **Bambu PLA Basic / Matte** | Nozzle `220 °C`, Bed `55 °C`, `Flow = 0.98`, `K = 0.020`, `MVS = 21 mm³/s`, Part Fan `100%`, Aux Fan `70%`. |
| **`bambu_p1s_04_base_config.json`** | **Bambu Studio 2.x P1S Base Schema** | Exact C++ type reference (`str` for scalars, `list[str]` for per-extruder/plate arrays) preventing `0xC0000005` CLI crashes during `--slice 0`. |

---

## Mandatory Engineering Invariants

1. **Strict Bambu Studio C++ JSON Types**: Keep every scalar as `str` (`"0"`, `"1"`, `"0.20"`) and every per-extruder setting as `list[str]`. Register all overridden process and filament keys in `different_settings_to_system` (`[proc_keys, fil_keys, ""]`) so Bambu Studio CLI/GUI never silently resets temperatures, retraction, or PA to stock presets (e.g. `Generic PETG HF @BBL P1S 0.6 nozzle` defaults to `220 °C` unless overridden!).
2. **Explicit `M900` Linear Advance on P1S**: Uncalibrated/non-RFID AMS slots (`cali_idx = -1`) report a fallback `k = 0.020`. Always emit `M900 K0.035` (`0.4 mm`) or `M900 K0.024` (`0.6 mm`) in `filament_start_gcode` alongside `enable_pressure_advance = "1"`.
3. **AMS Humidity Scale (`1..5`)**: In Bambu MQTT, `5 = Grade A` (driest) and `1 = Grade E` (wettest). Require `ams_humidity >= 3` (`Grade A–C`, `RH <= 20%`) for PETG-HF; if `<= 2` (`Grade D–E`), dry at `65 °C` for `4–6 h`.
4. **CoreXY Safe Infill**: Never use `Grid` infill; use `Gyroid` or `Crosshatch` only.
