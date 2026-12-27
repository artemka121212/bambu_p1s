---
trigger: always_on
---

# Bambu Lab P1S Hardware & AMS Rules

1. **Build Envelope, Cutter Zone & Nozzle Pair (`0.4 + 0.6 mm`)**:
   - Usable printable volume: `256 x 256 x 250 mm` (`256 mm` nominal P1S frame; keep Z `<= 250 mm` for PTFE/toolhead clearance).
   - Keep geometry and brims out of the front-left `18 x 28 mm` cutter lever zone (`bed_exclude_area = ["0x0", "18x0", "18x28", "0x28"]`).
   - Preferred nozzles: `0.4 mm` (`Bambu PETG HF @BBL P1S 0.4 nozzle`, `GFG02`) for precision mechanics and `0.6 mm` (`Generic PETG HF @BBL P1S 0.6 nozzle`, `GFSG96`) for large structural panels within the `~18–22 mm³/s` P1S melt limit (`0.2` and `0.8 mm` also supported).

2. **Textured PEI Thermal, Fan & PA Profiles**:
   - **PLA / PLA+**: Nozzle `220 / 215 °C`, Bed `55–60 °C`, Part fan `100%`, Aux fan `50–70%`, Exhaust `70%`. Crack front door or top glass if ambient `> 22 °C` to keep chamber `< 38 °C`.
   - **Black PETG-HF / DeepLee & ELEGOO Rapid PETG (`profiles/petg_rapid_black_bs29_v2.json`, `profiles/black_petg_hf_calibrated.json`)**: Nozzle `240 °C` (`0.4 mm`) / `230→235 °C` (`0.6 mm`), Bed `75 °C`, `Flow = 0.945–0.96`, `MVS = 18–22 mm³/s`, Part fan `25–50%` (`100%` on overhangs `>= 10%`, off first `1–3` layers), **Aux Fan MUST BE `0%` (OFF)**, Exhaust `40%`, `Slope/Spiral Lift`, and explicit `M900` PA injection (`K0.036/0.035` on `0.4 mm`, `K0.025/0.024` on `0.6 mm`) in `filament_start_gcode`. Avoid `0.08 mm` layer height on PETG; let PEI cool `< 40 °C` before detaching large flat panels.
   - **ELEGOO ASA / ABS (`profiles/elegoo_asa_abs.json`)**: Nozzle `260→265 °C`, Bed `100 °C` (pre-soak 15–20 min with enclosure closed), **Aux Fan `0%`**, outer brim, and post-print chamber venting.

3. **AMS Safety, Cardboard Spools & Drying**:
   - **NEVER** load flexible `TPU` (`profiles/elegoo_tpu_95a.json`) into the AMS (feed from the rear external spool holder directly into the Direct Drive extruder).
   - DeepLee and ELEGOO ship on **cardboard spools** without RFID: fit snap-on plastic rim adapter rings before loading into an enclosed AMS to prevent roller slip and paper dust.
   - Dry hygroscopic PETG/ASA at `65 °C` for `6–8 h` (`RH <= 20%`). **NEVER** dry `> 50 °C` while any PLA spool is in the same dryer/AMS unit.
