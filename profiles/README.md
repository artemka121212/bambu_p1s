# `profiles/` — Calibrated Filament Presets & Bambu Lab P1S Base Schema

Machine-readable JSON presets for **Bambu Lab P1S** (`256 × 256 × 250 mm` usable printable envelope / `256 mm` nominal frame, cutter exclusion `0..18 × 0..28 mm`, **Textured PEI Plate**), injected into `.3mf` projects by [`scripts/bambu_project_builder.py`](../scripts/bambu_project_builder.py) and verified via headless **Bambu Studio `02.09.02.65`** CLI slicing.

> **Complete Brand & Application Reference:** [`DEEPLEE_ELEGOO_GUIDE.md`](DEEPLEE_ELEGOO_GUIDE.md) — full OEM comparison, drying temps, cardboard-spool AMS tips, and best applications for DeepLee & ELEGOO filaments (Rapid PETG, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A).

---

## Profile Catalog

| File | Preset / Material | Key Calibrated Parameters |
| :--- | :--- | :--- |
| **`petg_rapid_black_bs29_v2.json`** | **DeepLee / ELEGOO PETG Rapid Black — BS 2.9.2 Q12** (`petg_rapid_bs29`, `deeplee_bs29`, `elegoo_bs29`, `petg_rapid_v2`) | Empirical 4-nozzle Rapid PETG matrix + **Bambu Studio 2.9.2** native surface/support controls: `cooling_slowdown_logic = consistent_surface` (uniform gloss), `enable_support_ironing = 1`, `counterbore_hole_bridging = partiallybridge`, `seam_placement_away_from_overhangs = 1`, `reduce_infill_retraction_mode = Disabled`, AMS drying metadata (`65 °C / 8 h`). |
| **`deeplee_petg_rapid.json`** | **DeepLee / ELEGOO PETG Rapid Black (`Q11`)** ([Guide EN](../deeplee_rapid_black_petg/README.md) / [RU](../deeplee_rapid_black_petg/README.ru.md)) | Nozzle `238 / 240 / 230→235 / 245 °C` (`0.2 / 0.4 / 0.6 / 0.8 mm`), Bed `75 °C`, `Flow = 0.96` (`0.945` on `0.6 mm`), `K = 0.055 / 0.036 / 0.025 / 0.018`, `MVS = 1.8 / 20 / 18 / 22 mm³/s`, `0.6 mm` anti-VFA `50 mm/s @ 3000 mm/s²`, `0.80 mm @ 45 mm/s` retract (`80%` before wipe), `Spiral Lift 0.30 mm`, end snap-retract `M104 S195 + G1 E-1.6 F3600`, **`Aux Fan = 0%`**. |
| **`deeplee_petg_rapid_white.json`** | **DeepLee / ELEGOO Rapid PETG White (Cosmetic BS 2.9.2)** | `0.4 mm` satin-white cosmetic profile: `235 °C`, Bed `75 °C`, `Flow = 0.95`, `K = 0.036`, `1.0 mm @ 45 mm/s` retract / `40 mm/s` deretract, `2.5 mm` wipe (`role_base_wipe_speed = 0 @ 100%`), `0.4 mm Spiral Lift`, `classic` walls, `crosshatch 8%`, `65 mm/s @ 2500 mm/s²` outer wall, **`Aux Fan = 0%`**. |
| **`black_petg_hf_calibrated.json`** | **Black PETG-HF Calibrated** (`bambu_petg_hf` / `black_petg_hf`) | Nozzle `240 °C` (all layers), Bed `75 °C`, `Flow = 0.96`, `MVS = 22 mm³/s`, `M900 K0.035` (`0.4 mm`) / `K0.024` (`0.6 mm`), Part Fan `25–45%` (`100%` overhangs), **`Aux Fan = 0%`**, Exhaust `40%`, `Spiral Lift`. |
| **`bambu_petg_basic.json`** | **Bambu PETG HF / Basic** | Synced with P1S PETG-HF calibration (`240 °C`, Bed `75 °C`, `Flow = 0.96`, `K = 0.035 / 0.024`, **`Aux Fan = 0%`**). |
| **`elegoo_petg_pro.json`** | **ELEGOO PETG Pro** (`0.4 / 0.6 mm`) | Nozzle `240→245 °C` (`0.6`: `235→240`), Bed `75 °C`, `Flow = 0.96`, `MVS = 18 mm³/s`, `K = 0.036 / 0.025`, lower stringing than Rapid PETG, **`Aux Fan = 0%`**. |
| **`deeplee_pla_plus_rapid.json`** | **DeepLee / ELEGOO Rapid PLA+** (`0.4 / 0.6 mm`) | Nozzle `220 °C`, Bed `60 °C`, `Flow = 0.98`, `K = 0.022 / 0.016`, `MVS = 21 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%` (keep chamber `< 38 °C`). |
| **`deeplee_pla_plus.json`** | **DeepLee PLA+** | Nozzle `220 / 215 °C`, Bed `60 °C`, `Flow = 0.98`, `K = 0.022`, `MVS = 18 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%`. |
| **`elegoo_pla_matte.json`** | **ELEGOO PLA Matte** (`0.4 mm`) | Nozzle `215 / 210 °C` (uniform chalk-matte finish), Bed `60 °C`, `Flow = 0.98`, `K = 0.022`, `MVS = 15 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%`. |
| **`bambu_pla_basic.json`** | **Bambu PLA Basic / Matte** | Nozzle `220 °C`, Bed `55 °C`, `Flow = 0.98`, `K = 0.020`, `MVS = 21 mm³/s`, Part Fan `100%`, Aux Fan `70%`. |
| **`elegoo_asa_abs.json`** | **ELEGOO ASA / ABS** (`0.4 / 0.6 mm`) | Nozzle `260→265 °C`, Bed `100 °C` (pre-soak 15–20 min enclosed), `Flow = 0.95`, `MVS = 16–18 mm³/s`, Part Fan `10–35%`, **`Aux Fan = 0%`**. |
| **`elegoo_tpu_95a.json`** | **ELEGOO / DeepLee TPU 95A** (`0.4 mm`, **Direct Drive Only**) | Nozzle `230 °C`, Bed `45 °C`, `Flow = 0.98`, `MVS = 3.6 mm³/s`, **`ams_compatible: false`** (external rear spool holder only). |
| **`bambu_p1s_04_base_config.json`** | **Bambu Studio `02.09.02.65` P1S Base Schema** | Strict C++ type reference (`str` scalars, `list[str]` arrays, 551 verified keys) preventing CLI crashes during `--slice 0`. |
| **`DEEPLEE_ELEGOO_GUIDE.md`** | **DeepLee & ELEGOO Field Guide** | Complete brand comparison, profile matrix, cardboard-spool AMS adapters, drying schedule, and engineering use-cases. |

---

## Usage Examples

```powershell
# Slice with the Bambu Studio 2.9.2 Rapid PETG profile (0.4 mm or 0.6 mm)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical

# Optional BS 2.9.2 flags (available on any profile)
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.4 --alternate-extra-wall --fuzzy-skin outer --fuzzy-noise perlin
```

---

## Mandatory Engineering Invariants

1. **Strict Bambu Studio C++ JSON Types:** Keep every scalar as `str` (`"0"`, `"1"`, `"0.20"`) and every per-extruder setting as `list[str]`. Register all overridden process and filament keys in `different_settings_to_system` (`[proc_keys, fil_keys, mach_keys]`) so Bambu Studio CLI/GUI never silently resets temperatures, retraction, or PA to stock presets.
2. **Explicit `M900` Linear Advance on P1S:** Non-RFID AMS slots fall back to firmware `K = 0.020`. Always emit `M900 K0.036` / `K0.035` (`0.4 mm`) or `M900 K0.025` / `K0.024` (`0.6 mm`) in `filament_start_gcode` alongside `enable_pressure_advance = "1"`.
3. **CoreXY Safe Infill:** Never use `Grid` infill; use `Gyroid` or `Crosshatch` only.
