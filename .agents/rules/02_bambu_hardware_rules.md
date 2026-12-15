---
trigger: always_on
---

# Bambu Lab P1S Hardware & AMS Rules

1. **Build Envelope, Cutter Zone & Nozzle Pair (`0.4 + 0.6 mm`)**:
   - Printable volume: `256 x 256 x 256 mm`. Keep geometry and brims out of the front-left `18 x 28 mm` cutter lever zone (`bed_exclude_area = ["0x0", "18x0", "18x28", "0x28"]`).
   - Preferred nozzles: `0.4 mm` (`Bambu PETG HF @BBL P1S 0.4 nozzle`, `GFG02`) for precision mechanics and `0.6 mm` (`Generic PETG HF @BBL P1S 0.6 nozzle`, `GFSG96`) for large structural panels (`~18-21 mm³/s` P1S hotend limit without `0.8 mm` mass penalty).

2. **Textured PEI Thermal, Fan & PA Profiles**:
   - **PLA / PLA+**: Nozzle `220 / 215°C`, Bed `55 - 60°C`, Part fan `100%`, Aux fan `50 - 70%`, Exhaust `70%`. Crack door/top glass if ambient `> 22°C` to keep chamber `< 38°C`.
   - **Black PETG-HF Calibrated (`profiles/black_petg_hf_calibrated.json`)**: Nozzle `240°C` (all layers), Bed `75°C`, `Flow = 0.96`, `MVS = 22 mm³/s`, Part fan `25 - 45%` (`100%` on overhangs `>= 10%`, off first `3` layers), **Aux Fan MUST BE `0%` (OFF)**, Exhaust `40%`, retract `0.8 mm @ 35 mm/s`, `Spiral Lift 0.4 mm`, and explicit `M900 K0.035` (`0.4 mm`) / `M900 K0.024` (`0.6 mm`) in `filament_start_gcode` (do not let uncalibrated AMS slots with `cali_idx == -1` override PA with `k = 0.02`). Avoid `0.08 mm` layer height on PETG (`0.12 - 0.20 mm` on `0.4 mm`; `0.24 mm` on `0.6 mm`); let PEI cool `< 40°C` before detaching large flat panels.

3. **AMS Safety & Humidity Scale (`1..5 -> Grade E..A`)**:
   - **NEVER** load flexible `TPU` into the AMS (use external rear spool holder only).
   - Check `ams_humidity` via `python scripts/bambu_p1s_client.py status`: `5 = Grade A` (dry) .. `3 = Grade C` (`RH <= 20%`) .. `2 = Grade D` (wet), `1 = Grade E` (very wet). Require `Index >= 3` (`Grade A-C`) for PETG; warn if `Index <= 2` (`Grade D-E`) to dry at `65°C` for `4-6 h`.

4. **Credentials Hygiene**:
   - Load `BAMBU_IP`, `BAMBU_SERIAL`, and `BAMBU_ACCESS_CODE` exclusively from git-ignored `.env` (never hardcode credentials in markdown or source files).
