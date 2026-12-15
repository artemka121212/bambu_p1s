🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# DeepLee PETG Rapid Black — Calibrated Bambu Lab P1S Profile (`0.2 / 0.4 / 0.6 / 0.8 mm`)

Empirically calibrated black PETG profile tuned specifically for **DeepLee PETG Rapid Black** (`#000000`, `1.27 g/cm³`) on the **Bambu Lab P1S** with a **Textured PEI Plate** (`256 × 256 × 256 mm`).

> **Machine-readable JSON presets:**
> - **Bambu Studio 2.9.2 Q12 addition** (`consistent_surface`, support ironing, counterbore bridging, AMS drying metadata): [`profiles/petg_rapid_black_bs29_v2.json`](../profiles/petg_rapid_black_bs29_v2.json)
> - 4-nozzle Q11 profile (`0.2 / 0.4 / 0.6 / 0.8 mm`, DeepLee & ELEGOO OEM-identical): [`profiles/deeplee_petg_rapid.json`](../profiles/deeplee_petg_rapid.json)
> - Structural `0.4 / 0.6 mm` Black PETG-HF preset: [`profiles/black_petg_hf_calibrated.json`](../profiles/black_petg_hf_calibrated.json)

---

## 1. 4-Nozzle Calibrated Matrix (`Q11`)

| Parameter | `0.2 mm` Stainless Steel | `0.4 mm` Hardened Steel | `0.6 mm` Hardened Steel | `0.8 mm` Hardened Steel |
| :--- | :---: | :---: | :---: | :---: |
| **Nozzle Temp (1st / Other)** | `238 °C` | `240 °C` | `230 / 235 °C` | `245 °C` |
| **Textured PEI Bed Temp** | `75 °C` | `75 °C` | `75 °C` | `75 °C` |
| **Flow Ratio** | `0.96` | `0.96` | `0.945` | `0.96` |
| **Max Volumetric Speed (MVS)** | `1.8 mm³/s` | `20.0 mm³/s` | `18.0 mm³/s` | `22.0 mm³/s` |
| **Pressure Advance (`M900`)** | `K0.055` | `K0.036` *(HF: `0.035`)* | `K0.025` *(HF: `0.024`)* | `K0.018` |
| **Layer Height (Min–Max)** | `0.10 mm` (`0.06–0.14`) | `0.20 mm` (`0.08–0.28`) | `0.24 mm` (`0.12–0.42`) | `0.32 mm` (`0.16–0.56`) |
| **Line Width (Outer / Inner)** | `0.22 mm` | `0.42 mm` | `0.62 mm` | `0.82 mm` |
| **Initial Layer Line Width** | `0.25 mm` | `0.50 mm` | `0.62 mm` | `0.82 mm` |
| **Elephant's Foot Comp.** | `0.10 mm` | `0.08 mm` | `0.15 mm` | `0.15 mm` |
| **Retraction** | `0.5 mm @ 30 mm/s` | `0.7 mm @ 35 mm/s` | `0.80 mm @ 45 mm/s` *(80% before wipe)* | `0.5 mm @ 35 mm/s` |
| **Z-Hop** | `0.15 mm` Slope Lift | `0.25 mm` Slope Lift | `0.30 mm` Spiral Lift | `0.30 mm` Slope Lift |
| **Part Cooling Fan** | `30–65%` | `25–50%` | `35–65%` | `30–60%` |
| **Overhang Fan** | `100%` (`>= 10%`) | `100%` (`>= 10%`) | `100%` (`>= 10%`) | `100%` (`>= 10%`) |
| **Auxiliary Cooling Fan** | **`0%` (OFF)** | **`0%` (OFF)** | **`0%` (OFF)** | **`0%` (OFF)** |
| **Exhaust Fan** | `40%` | `40%` | `40%` | `40%` |
| **Outer / Inner Wall Speed** | `50 / 80 mm/s` | `110 / 200 mm/s` | `50 / 145 mm/s` | `60 / 80 mm/s` |
| **Bridge Speed / Flow** | `18 mm/s` / `0.95` | `22 mm/s` / `0.94` | `30 mm/s` / `0.85` | `18 mm/s` / `0.90` |

---

## 2. Critical Bambu Lab P1S Rules for DeepLee PETG Rapid Black

1. **Auxiliary Fan MUST Stay `0%` (OFF):** Any Aux Fan airflow across PETG causes asymmetric corner lifting and layer delamination. Always verify `M106 P2 S0` (verified automatically by [`scripts/gcode_inspector.py`](../scripts/gcode_inspector.py)).
2. **Explicit `M900 K...` Injection:** Non-RFID spools such as DeepLee report `cali_idx == -1` in the AMS, which causes Bambu firmware to fall back to `K = 0.020`. Our builder injects explicit `M900 K0.036` / `K0.035` (`0.4 mm`) or `K0.025` / `K0.024` (`0.6 mm`) directly into `filament_start_gcode`.
3. **Drying & AMS Humidity Policy:**
   - Bambu MQTT humidity scale: `5 = Grade A (Dry)` .. `3 = Grade C (RH <= 20%)` .. `1 = Grade E (Very Wet)`.
   - Print **DeepLee PETG Rapid Black** only at **Index `>= 3` (`Grade A–C`)**.
   - If `Index <= 2`, dry at **`65 °C` for `4–6 h`** (AMS 2 Pro remote preset: `python scripts/bambu_p1s_client.py dry --preset petg --confirm-user-approved`).
4. **Textured PEI Removal:** Let the bed cool **below `40 °C`** before detaching large flat parts to avoid warping or damaging the PEI coating.
5. **CoreXY Infill & Z-Hop:** Never use `Grid` infill (nozzle collisions at CoreXY speeds). Use `Gyroid` or `Crosshatch` with `Slope Lift` / `Spiral Lift` and `reduce_infill_retraction = 0`.

---

## 3. Empirical Mechanical Clearances (P1S Black PETG)

| Joint / Feature | Clearance (`mm`) |
| :--- | :---: |
| Snug butterfly / dovetail key | `0.08 mm` |
| Tight Fit-Check coupon test | `0.04 mm` |
| Sliding rail / linear slot | `0.30 mm` |
| Horizontal teardrop hinge (radial) | `0.16 mm` |
| Cantilever snap pin | `0.15 mm` |
| 45° FDM helical thread (radial) | `0.30 mm` |

---

## 4. Usage Examples

```powershell
# 0.4 mm hardened steel precision part
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material deeplee_petg_rapid --nozzle 0.4 --mode precision --ams-slot 1

# 0.6 mm hardened steel structural panel (BS 2.9.2 Q12 profile with consistent_surface & support ironing)
python scripts/bambu_project_builder.py part.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 1

# 0.2 mm stainless steel fine detail
python scripts/bambu_project_builder.py detail.step --material deeplee_petg_rapid --nozzle 0.2 --mode aesthetic
```
