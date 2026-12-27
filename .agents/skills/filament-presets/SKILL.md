---
name: filament-presets
description: >-
  Calibrated filament profiles, temperatures, volumetric speeds, multi-nozzle pressure advance
  (M900), cooling, drying, and cavity-bridging parameters for Bambu Lab P1S
  (DeepLee/ELEGOO Rapid PETG Black & White, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A, Bambu PETG-HF/PLA).
---

# Calibrated Filament Presets (Bambu Lab P1S — Textured PEI)

Machine-readable JSON profiles live in [profiles/](..\..\..\profiles) and are injected into `.3mf` projects by [bambu_project_builder.py](..\..\..\scripts\bambu_project_builder.py).

## Quick Comparison Matrix

| Preset Key | Nozzle (1st / Other) | Bed (Textured PEI) | Max Vol. Flow | Flow Ratio | PA (`0.4 / 0.6 mm`) | Part Fan | Aux Fan |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`petg_rapid_black_bs29_v2`** *(BS 2.9.2 Q12)* | **`238 / 240 / 230→235 / 245 °C`** (`0.2/0.4/0.6/0.8`) | **`75 °C`** | **`1.8 / 20 / 18 / 22 mm³/s`** | **`0.96`** (`0.945` on `0.6`) | **`0.055 / 0.036 / 0.025 / 0.018`** (`+M900`) | **`25–65%`** (`consistent_surface`, `100%` ovh) | **`0% (OFF)`** |
| **`deeplee_petg_rapid`** *(4-nozzle Q11)* | **`238 / 240 / 230→235 / 245 °C`** (`0.2/0.4/0.6/0.8`) | **`75 °C`** | **`1.8 / 20 / 18 / 22 mm³/s`** | **`0.96`** (`0.945` on `0.6`) | **`0.055 / 0.036 / 0.025 / 0.018`** (`+M900`) | **`25–65%`** (`100%` ovh) | **`0% (OFF)`** |
| **`deeplee_petg_rapid_white`** *(0.4 cosmetic)* | **`235 °C / 235 °C`** | **`75 °C`** | **`20 mm³/s`** | **`0.95`** | **`0.036`** (`+M900`) | **`25–50%`** (`consistent_surface`, `100%` ovh) | **`0% (OFF)`** |
| **`black_petg_hf_calibrated`** | **`240 °C / 240 °C`** | **`75 °C`** | **`22 mm³/s`** | **`0.96`** | **`0.035 / 0.024`** (`+M900`) | **`25–45%`** (`55%` on `0.6`, `100%` ovh) | **`0% (OFF)`** |
| `elegoo_petg_pro` (`0.4 / 0.6 mm`) | `240→245 °C` (`0.6`: `235→240`) | `75 °C` | `18 mm³/s` | `0.96` (`0.95` on `0.6`) | `0.036 / 0.025` (`+M900`) | `25–55%` | **`0% (OFF)`** |
| `bambu_petg_basic` | `240 °C / 240 °C` | `75 °C` | `22 mm³/s` | `0.96` | `0.035 / 0.024` (`+M900`) | `25–45%` (`100%` ovh) | **`0% (OFF)`** |
| `deeplee_pla_plus_rapid` (`0.4 / 0.6 mm`) | `220 °C / 220 °C` | `60 °C` | `21 mm³/s` | `0.98` | `0.022 / 0.016` (`+M900`) | `100%` | `50%` |
| `deeplee_pla_plus` | `220 °C / 215 °C` | `60 °C` | `18 mm³/s` | `0.98` | `0.022` | `100%` | `50%` |
| `elegoo_pla_matte` (`0.4 mm` matte) | `215 °C / 210 °C` | `60 °C` | `15 mm³/s` | `0.98` | `0.022` (`+M900`) | `100%` | `50%` |
| `bambu_pla_basic` | `220 °C / 220 °C` | `55 °C` | `21 mm³/s` | `0.98` | `0.020` | `100%` | `70%` |
| `elegoo_asa_abs` (`0.4 / 0.6 mm`) | `260→265 °C` (`0.6`: `255→260`) | `100 °C` | `16–18 mm³/s` | `0.95` | `0.028 / 0.020` (`+M900`) | `10–35%` | **`0% (OFF)`** |
| `elegoo_tpu_95a` (`0.4 mm`, **Direct Drive only**) | `230 °C` | `45 °C` | `3.6 mm³/s` | `0.98` | `PA off` | `60–100%` | **`0% (OFF)`** |

> Full DeepLee & ELEGOO field guide (OEM parity, drying table, cardboard spool adapters, and best applications): [DEEPLEE_ELEGOO_GUIDE.md](..\..\..\profiles\DEEPLEE_ELEGOO_GUIDE.md).

## Critical Material Physics & Failure Prevention on P1S

1. **PETG Thermal & Cooling Discipline**:
   - Keep `additional_cooling_fan_speed = ["0"]` (**Aux Fan `0%` MANDATORY**) and cap continuous Part Fan to `25–50%` (`35–65%` on `0.6 mm` Rapid PETG, boosting to `100%` only on overhangs `>= 10%`).
   - Use `Slope Lift` / `Spiral Lift` and `reduce_infill_retraction = "0"` (`reduce_infill_retraction_mode = "Disabled"`).
   - Let the Textured PEI plate cool **`< 40 °C`** before detaching large flat PETG parts.
2. **Explicit `M900` Linear Advance Injection**:
   - Non-RFID AMS spools fall back to firmware `K = 0.020`. Always emit calibrated `M900 K...` into `filament_start_gcode` alongside `enable_pressure_advance = "1"`, and register overridden keys in `different_settings_to_system`.
3. **PLA Chamber Heat-Creep & Drying Guard**:
   - Keep P1S chamber `< 38 °C` when printing PLA/PLA+ (crack front door or top glass if ambient `> 22 °C`).
   - Never dry PLA above `50 °C`.
4. **Cardboard Spools & TPU**:
   - Fit snap-on plastic rim rings on cardboard spools inside an enclosed AMS.
   - **NEVER** load flexible TPU into the AMS — feed from the external rear spool holder only.
