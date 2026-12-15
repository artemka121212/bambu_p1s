---
name: filament-presets
description: >-
  Calibrated filament profiles, temperatures, volumetric speeds, dual-nozzle pressure advance
  (M900 K0.035 / K0.024), cooling, AMS humidity scale (1..5 -> Grade E..A), and cavity-bridging
  parameters for Bambu Lab P1S (Black PETG-HF Calibrated, Bambu PLA/PETG, DeepLee PLA+, DeepLee PETG Rapid).
---

# Calibrated Filament Presets (Bambu Lab P1S — 0.4mm & 0.6mm Nozzles, Textured PEI)

Machine-readable JSON profiles live in [profiles/](..\..\..\profiles) and are injected into `.3mf` projects by [bambu_project_builder.py](..\..\..\scripts\bambu_project_builder.py).

## Quick Comparison Matrix

| Preset Key | Nozzle (1st / Other) | Bed (Textured PEI) | Max Vol. Flow | Flow Ratio | PA (`0.4 / 0.6 mm`) | Part Fan | Aux Fan |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`black_petg_hf_calibrated`** *(default)* | **`240°C / 240°C`** | **`75°C`** | **`22 mm³/s`** | **`0.96`** | **`0.035 / 0.024`** (`+M900`) | **`25–45%`** (`55%` on `0.6`, `100%` ovh) | **`0% (OFF)`** |
| `bambu_petg_basic` | `240°C / 240°C` | `75°C` | `22 mm³/s` | `0.96` | `0.035 / 0.024` (`+M900`) | `25–45%` (`100%` ovh) | **`0% (OFF)`** |
| **`petg_rapid_black_bs29_v2`** *(BS 2.9.2 Q12)* | **`238 / 240 / 230→235 / 245°C`** (`0.2/0.4/0.6/0.8`) | **`75°C`** | **`1.8 / 20 / 18 / 22 mm³/s`** | **`0.96`** (`0.945` on `0.6`) | **`0.055 / 0.036 / 0.025 / 0.018`** (`+M900`) | **`25–65%`** (`consistent_surface`, `100%` ovh) | **`0% (OFF)`** |
| **`deeplee_petg_rapid`** *(4-nozzle Q11)* | **`238 / 240 / 230→235 / 245°C`** (`0.2/0.4/0.6/0.8`) | **`75°C`** | **`1.8 / 20 / 18 / 22 mm³/s`** | **`0.96`** (`0.945` on `0.6`) | **`0.055 / 0.036 / 0.025 / 0.018`** (`+M900`) | **`25–65%`** (`0%` Aux, `100%` ovh) | **`0% (OFF)`** |
| `deeplee_pla_plus` | `220°C / 215°C` | `60°C` | `18 mm³/s` | `0.98` | `0.022` | `100%` | `50%` |
| `bambu_pla_basic` | `220°C / 220°C` | `55°C` | `21 mm³/s` | `0.98` | `0.020` | `100%` | `70%` |

## Critical Material Physics & Failure Prevention on P1S

1. **Empirically Calibrated Black PETG-HF (`240°C / 75°C / Flow 0.96`)**:
   - Printing PETG-HF at `255/250°C` causes stringing and blobs on `37°–42°` snap-clips, V-rails, and `45°` FDM threads; **`240°C` all layers** eliminates stringing while maintaining peak layer fusion.
   - Keep `additional_cooling_fan_speed = ["0"]` (**Aux Fan `0%` MANDATORY**) and cap continuous Part Fan to **`25–45%`** (`close_fan_the_first_x_layers = "3"`, `during_print_exhaust_fan_speed = "40"`, `slow_down_layer_time = "8"`), boosting to **`100%` only on overhangs `>= 10%`**. Excessive continuous part fan (`70–80%`) weakens PETG interlayer weld strength.
   - Retraction & travel: `0.8 mm @ 35 mm/s`, **`Spiral Lift` (`0.4 mm`)**, and **`reduce_infill_retraction = "0"`** so the nozzle never drags oozed PETG across Gyroid infill.
   - **Cool-Down Before Removal**: Let the Textured PEI plate cool **`< 40°C`** before detaching large flat PETG panels (`>= 160–240 mm`) so hot plastic never warps permanently.

2. **Explicit `M900` Linear Advance Override vs Uncalibrated AMS Slots**:
   - Non-RFID / uncalibrated AMS slots (`cali_idx = -1`) report a firmware fallback `k = 0.020` over MQTT. Never let uncalibrated AMS `k = 0.020` overwrite empirical PA, and always append **`M900 K0.035`** (`0.4 mm` nozzle) or **`M900 K0.024`** (`0.6 mm` nozzle) into `filament_start_gcode` alongside `enable_pressure_advance = "1"`, plus register all filament keys in `different_settings_to_system[1]` (note: stock `Generic PETG HF @BBL P1S 0.6 nozzle` defaults to `220°C` if left un-overridden!).

3. **Dual-Nozzle (`0.4 mm + 0.6 mm`) Hotend Ceiling (`~18–21 mm³/s`)**:
   - Use **`0.4 mm` nozzle** (`0.42 mm` line width, `0.16–0.20 mm` layer, `160/240 mm/s`, `elefant_foot_compensation = 0.08 mm`) for precision mechanics, dovetail keys, hinges, latches, and cradles.
   - Use **`0.6 mm` nozzle** (`0.62 mm` line width, `0.24 mm` layer, `120/145 mm/s`, `elefant_foot_compensation = 0.15 mm`, `Generic PETG HF @BBL P1S 0.6 nozzle`) for large structural panels and heavy-duty clamps. Avoid `0.8 mm` (drops speed to `~64 mm/s` at the `21 mm³/s` P1S melt limit while adding `+25–35%` wall mass and coarsening snap teeth).
   - Keep `xy_hole_compensation = "0"`, `xy_contour_compensation = "0"`, and `enable_arc_fitting = "1"` (`G2/G3` arcs).

4. **PETG Layer Height & Bridging Across Internal Cavities**:
   - Avoid `0.08 mm` with viscous PETG (`0.12–0.20 mm` on `0.4 mm` nozzle; `0.24 mm` on `0.6 mm` nozzle).
   - Bridge speed **`25 mm/s` (`bridge_flow = 0.95`) for PETG** and **`25–30 mm/s` (`bridge_flow = 1.0`) for PLA**.

5. **PLA Chamber Heat Creep Prevention**:
   - Keep P1S chamber below `38°C` when printing PLA/PLA+ (exhaust fan `70%`, crack front door or top glass if ambient `> 22°C`).

6. **AMS Humidity Scale (`1..5` -> `Grade E..A`) & TPU Safety**:
   - In Bambu MQTT (`bambu_p1s_client.py status`), **`5 = Grade A` (driest)**, `4 = Grade B`, `3 = Grade C` (`RH <= 20%`), **`2 = Grade D` (wet)**, **`1 = Grade E` (very wet)**.
   - Require **`ams_humidity >= 3` (`Grade A–C`)** for PETG/PETG-HF; warn ONLY when **`ams_humidity <= 2` (`Grade D–E`)** to dry the spool at `65°C` for `4–6 h`.
   - **NEVER** load flexible TPU into the AMS (feed from external rear spool holder only).
