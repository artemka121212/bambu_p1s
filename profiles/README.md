# `profiles/` — Calibrated Filament Presets & Bambu Lab P1S / X2D Base Schemas

Machine-readable JSON presets for **Bambu Lab P1S** (`256 × 256 × 250 mm` usable envelope, cutter exclusion `0..18 × 0..28 mm`) and **Bambu Lab X2D** (`256 × 256 × 260 mm` single-nozzle / `235.5 × 256 × 256 mm` dual-nozzle common zone with `0..20.5 mm` left main-nozzle-only strip, `65 °C` active chamber, `120 °C` bed, **Textured PEI Plate**), injected into `.3mf` projects by [`scripts/bambu_project_builder.py`](../scripts/bambu_project_builder.py) (`--printer p1s|x2d`) and verified via headless **Bambu Studio `02.09.02.65`** CLI slicing.

> **Complete Brand & Application Reference:** [`DEEPLEE_ELEGOO_GUIDE.md`](DEEPLEE_ELEGOO_GUIDE.md) — full OEM comparison, drying temps, cardboard-spool AMS tips, and best applications for DeepLee & ELEGOO filaments (Rapid PETG, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A).

---

## Profile Catalog

| File | Preset / Material | Key Calibrated Parameters |
| :--- | :--- | :--- |
| **`petg_rapid_black_bs29_v2.json`** *(new addition)* | **DeepLee / ELEGOO PETG Rapid Black — BS 2.9.2 Q12** (`petg_rapid_bs29`, `deeplee_bs29`, `elegoo_bs29`, `petg_rapid_v2`) | Empirical 4-nozzle Rapid PETG matrix + **Bambu Studio 2.9.2** native surface/support controls: `cooling_slowdown_logic = consistent_surface` (uniform gloss), `enable_support_ironing = 1`, `counterbore_hole_bridging = partiallybridge`, `seam_placement_away_from_overhangs = 1`, `reduce_infill_retraction_mode = Disabled`, native AMS 2 Pro drying metadata (`65 °C / 8 h`). |
| **`deeplee_petg_rapid.json`** | **DeepLee / ELEGOO PETG Rapid Black (`Q11`)** ([Guide EN](../deeplee_rapid_black_petg/README.md) / [RU](../deeplee_rapid_black_petg/README.ru.md)) | Nozzle `238 / 240 / 230→235 / 245 °C` (`0.2 / 0.4 / 0.6 / 0.8 mm`), Bed `75 °C`, `Flow = 0.96` (`0.945` on `0.6 mm`), `K = 0.055 / 0.036 / 0.025 / 0.018`, `MVS = 1.8 / 20 / 18 / 22 mm³/s`, `0.6 mm` anti-VFA `50 mm/s @ 3000 mm/s²`, `0.80 mm @ 45 mm/s` retract (`80%` before wipe), `Spiral Lift 0.30 mm`, end snap-retract `M104 S195 + G1 E-1.6 F3600`, **`Aux Fan = 0%`**. |
| **`deeplee_petg_rapid_white.json`** | **DeepLee / ELEGOO Rapid PETG White (Cosmetic BS 2.9.2)** | `0.4 mm` satin-white cosmetic profile: `235 °C`, Bed `75 °C`, `Flow = 0.95`, `K = 0.036`, `1.0 mm @ 45 mm/s` retract / `40 mm/s` deretract, `2.5 mm` wipe (`role_base_wipe_speed = 0 @ 100%`), `0.4 mm Spiral Lift`, `classic` walls, `crosshatch 8%`, `65 mm/s @ 2500 mm/s²` outer wall, **`Aux Fan = 0%`**. |
| **`black_petg_hf_calibrated.json`** | **Black PETG-HF Calibrated** (`bambu_petg_hf` / `black_petg_hf`) | Nozzle `240 °C` (all layers), Bed `75 °C`, `Flow = 0.96`, `MVS = 22 mm³/s`, `M900 K0.035` (`0.4 mm`) / `K0.024` (`0.6 mm`), Part Fan `25–45%` (`100%` overhangs), **`Aux Fan = 0%`**, Exhaust `40%`, `Spiral Lift`. |
| **`bambu_petg_basic.json`** | **Bambu PETG HF / Basic** | Synced with P1S PETG-HF calibration (`240 °C`, Bed `75 °C`, `Flow = 0.96`, `K = 0.035 / 0.024`, **`Aux Fan = 0%`**). |
| **`deeplee_pla_plus_rapid.json`** | **DeepLee Rapid PLA+** (`0.4 / 0.6 mm`) | Nozzle `220 °C`, Bed `60 °C`, `Flow = 0.98`, `K = 0.022 / 0.016`, `MVS = 21 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%` (keep chamber `< 38 °C`). |
| **`deeplee_pla_plus.json`** | **DeepLee PLA+** | Nozzle `220 / 215 °C`, Bed `60 °C`, `Flow = 0.98`, `K = 0.022`, `MVS = 18 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%` (keep chamber `< 38 °C`). |
| **`elegoo_pla_matte.json`** | **ELEGOO PLA Matte Beige** (`0.4 mm`) | Nozzle `215 / 210 °C` (uniform chalk-matte finish), Bed `60 °C`, `Flow = 0.98`, `K = 0.022`, `MVS = 15 mm³/s`, Part Fan `100%`, Aux Fan `50%`, Exhaust `70%`. |
| **`elegoo_petg_pro.json`** | **ELEGOO PETG Pro** (`0.4 / 0.6 mm`) | Nozzle `240–245 °C`, Bed `75 °C`, `Flow = 0.96`, `MVS = 18 mm³/s` P1S / `24 mm³/s` X2D, `K = 0.036 / 0.025`, lower stringing than Rapid PETG, **`Aux Fan = 0%`**. |
| **`elegoo_asa_abs.json`** | **ELEGOO ASA / ABS** (`0.4 / 0.6 mm`) | Nozzle `260 → 265 °C`, Bed `100 °C`, **`65 °C` active chamber on X2D** (`M141 S65`), `Flow = 0.95`, `MVS = 15 mm³/s` P1S / `24 mm³/s` X2D, Part Fan `10–30%`, **`Aux Fan = 0%`**. |
| **`elegoo_tpu_95a.json`** | **ELEGOO / DeepLee TPU 95A** (`0.4 / 0.6 mm`, **Direct Drive Only**) | Nozzle `230 °C`, Bed `45 °C`, `Flow = 1.00`, `MVS = 3.6–5.0 mm³/s`, **`ams_compatible: false`** (never load in AMS; feed external rear or X2D Direct Drive Nozzle 1). |
| **`bambu_pla_basic.json`** | **Bambu PLA Basic / Matte** | Nozzle `220 °C`, Bed `55 °C`, `Flow = 0.98`, `K = 0.020`, `MVS = 21 mm³/s`, Part Fan `100%`, Aux Fan `70%`. |
| **`bambu_p1s_04_base_config.json`** | **Bambu Studio `02.09.02.65` P1S Base Schema** | Strict C++ type reference (`str` scalars, `list[str]` arrays, 551 verified keys) preventing `0xC0000005` CLI crashes during `--slice 0`. |
| **`bambu_x2d_04_base_config.json`** | **Bambu Studio `02.09.02.65` X2D Base Schema** | Verified dual-nozzle X2D schema (627 keys, Direct Drive `[0..2]` + Bowden `[3..5]`, `Textured PEI Plate`, `65 °C` active chamber `M141`/`M145`, zero-purge dual-nozzle `--dual`). |
| **`DEEPLEE_ELEGOO_GUIDE.md`** | **DeepLee & ELEGOO Field Guide** | Complete brand comparison, profile matrix, cardboard-spool AMS adapters, drying schedule, and engineering use-cases. |
| **`spools.example.json`** | **Local Spool Ledger Template** | Sanitized template for `profiles/spools.json` (`p1s`) and `profiles/spools_x2d.json` (`x2d`) (git-ignored) used by [`scripts/spool_ledger.py`](../scripts/spool_ledger.py). |

---

## Addition Notes: `petg_rapid_black_bs29_v2.json` — What, How, and Why

### What Changed (vs. Earlier `0.6 mm` / BS `2.4` Defaults)

1. **`0.6 mm` Thermal Split (`230 °C` 1st layer / `235 °C` body) + `Flow = 0.945` + `50 mm/s @ 3000 mm/s²` Outer Wall**
   - **Why:** A `0.6 mm` hardened nozzle deposits ~2.2× more cross-sectional melt than `0.4 mm`. At `240 °C` and `90 mm/s`, Rapid PETG shows belt-frequency VFA rippling on flat black panels and oozes during travel hops; dropping outer walls to `50 mm/s` (`3000 mm/s²`) removes VFA, and stepping temp down to `230 / 235 °C` with `Flow = 0.945` compensates for the longer dwell time in the melt zone so corners stay sharp and clean.
2. **Retraction (`0.80 mm @ 45 mm/s`, `80%` before wipe, `1.0 mm` min travel) + `Spiral Lift 0.30 mm` + End Snap-Retract (`M104 S195` + `G1 E-1.6 F3600`)**
   - **Why:** Large-bore PETG drools on long travels and during park moves. Performing `80%` of retraction before wiping breaks the melt thread inside the wall; `Spiral Lift` shears micro-wisps cleanly; dropping hotend target to `195 °C` with a crisp `-1.6 mm` snap-retract in `filament_end_gcode` eliminates the final surface blob at print end.
3. **Staged Cooling (`fan_off_first_layers = 1`, `full_fan_speed_layer = 3`, `35–65%` Part Fan, `Aux Fan = 0%`) + Tighter Bridging (`30 mm/s @ 0.85` flow)**
   - **Why:** Starting gentle part cooling on Layer 2 (ramping to full by Layer 3) locks PEI adhesion on Layer 1 while preventing elephant-foot curl on `0.6 mm` thick beads. Keeping `Aux Fan = 0%` remains mandatory to prevent asymmetric corner lifting. Faster, slightly under-extruded bridges (`30 mm/s`, `0.85` flow) pull PETG spans taut instead of sagging.
4. **Verified Bambu Studio `2.9.2` Schema Upgrades (`bs29_features` + `consistent_surface`)**
   - **`cooling_slowdown_logic = ["consistent_surface"]` (`transition_distance = 10 mm`):** Prevents the slicer from abruptly slowing outer walls on short layers — eliminating horizontal matte-to-gloss sheen transitions on black PETG.
   - **`enable_support_ironing = "1"` (`zig-zag`, `10%` flow, `0.15 mm` spacing, `30 mm/s`):** Irons support-interface roofs flat whenever supports are enabled, leaving cleaner overhang undersides without requiring a second filament.
   - **`counterbore_hole_bridging = "partiallybridge"`:** Generates automatic support-free bridge struts across recessed screw pockets on imported STLs (verified via round-trip against BS `02.09.02.65`, which strictly requires `partiallybridge` / `sacrificiallayer`).
   - **`seam_placement_away_from_overhangs = "1"`:** Prevents Z-seam start/stop blemishes from destabilizing overhang walls.
   - **`reduce_infill_retraction_mode = "Disabled"`:** Explicitly overrides BS `2.9.2`'s new `Auto` mode when `reduce_infill_retraction = "0"`, stopping PETG travel ooze across Gyroid infill.
   - **Native `filament_dev_ams_drying_*` metadata:** Embeds `65 °C / 8 h` (cool `45 °C`) drying parameters directly into `.3mf` filament metadata for AMS 2 Pro.

### How to Use

```powershell
# Slice with the new Bambu Studio 2.9.2 Rapid PETG profile (0.4 mm or 0.6 mm)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision --ams-slot 1
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 2

# Optional BS 2.9.2 flags (available on any profile)
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.4 --alternate-extra-wall --fuzzy-skin outer --fuzzy-noise perlin

# Bambu Lab X2D: high-flow single nozzle (26/30 mm³/s), zero-purge dual-nozzle breakaway, and 65 °C active-chamber ASA
python scripts/bambu_project_builder.py part.step --printer x2d --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical
python scripts/bambu_project_builder.py overhang.step --printer x2d --material petg_rapid_bs29 --dual
python scripts/bambu_project_builder.py outdoor_mount.step --printer x2d --material elegoo_asa_abs --chamber-temp 65
```

---

## Mandatory Engineering Invariants

1. **Strict Bambu Studio C++ JSON Types:** Keep every scalar as `str` (`"0"`, `"1"`, `"0.20"`) and every per-extruder setting as `list[str]`. Register all overridden process and filament keys in `different_settings_to_system` (`[proc_keys, fil_keys, mach_keys]`) so Bambu Studio CLI/GUI never silently resets temperatures, retraction, or PA to stock presets (e.g., `Generic PETG HF @BBL P1S 0.6 nozzle` defaults to `220 °C` unless overridden).
2. **Explicit `M900` Linear Advance on P1S:** Non-RFID AMS slots (`cali_idx = -1`) fall back to firmware `K = 0.020`. Always emit `M900 K0.036` / `K0.035` (`0.4 mm`) or `M900 K0.025` / `K0.024` (`0.6 mm`) in `filament_start_gcode` alongside `enable_pressure_advance = "1"`.
3. **AMS Humidity Scale (`1..5` → `Grade E..A`):** Require `ams_humidity >= 3` (`Grade A–C`, `RH <= 20%`) for PETG; if `<= 2`, dry at `65 °C` for `6–8 h`.
4. **CoreXY Safe Infill:** Never use `Grid` infill; use `Gyroid` or `Crosshatch` only.
