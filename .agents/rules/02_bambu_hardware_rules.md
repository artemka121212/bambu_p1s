---
trigger: always_on
---

# Bambu Lab P1S / X2D Hardware & AMS Rules

1. **Multi-Printer Envelopes, Keep-Out Zones & Nozzle Pairs (`--printer p1s|x2d`, default `p1s`)**:
   - **Bambu Lab P1S**: Printable volume `256 x 256 x 250 mm` usable Z (`256 mm` nominal frame; keep Z `<= 250 mm`). Keep geometry and brims out of the front-left `18 x 28 mm` cutter lever zone (`bed_exclude_area = ["0x0", "18x0", "18x28", "0x28"]`). Preferred nozzles: `0.4 mm` (`Bambu PETG HF @BBL P1S 0.4 nozzle`, `GFG02`) and `0.6 mm` (`Generic PETG HF @BBL P1S 0.6 nozzle`, `GFSG96`) within `~18-22 mm³/s` melt limit.
   - **Bambu Lab X2D**: Dual-nozzle single toolhead (`Nozzle 1 = Direct Drive`, `Nozzle 2 = Rear Bowden`). Single-nozzle volume `256 x 256 x 260 mm` (`261 mm` nominal); dual-nozzle common zone `235.5 x 256 x 256 mm` (left `0..20.5 mm` X strip is Main Direct-Drive Nozzle 1 only; no P1S cutter box). Hardened steel nozzles (`0.2–0.8 mm`), `120 °C` max bed, **`65 °C` active chamber heater (`M141 S65`)**, up to `40 mm³/s` standard flow, **zero cross-nozzle purge (`0 mm³`) on `--dual`**, and **Textured PEI Plate** (`Cool Plate` / `3D Effect Plate` unsupported).

2. **Textured PEI Thermal, Fan & PA Profiles**:
   - **PLA / PLA+**: Nozzle `220 / 215°C`, Bed `55 - 60°C`, Part fan `100%`, Aux fan `50 - 70%`, Exhaust `70%`. Crack P1S door/top glass if ambient `> 22°C` to keep chamber `< 38°C`.
   - **Black PETG-HF / DeepLee & ELEGOO Rapid PETG (`profiles/petg_rapid_black_bs29_v2.json`, `profiles/black_petg_hf_calibrated.json`)**: Nozzle `240°C` (`0.4 mm`) / `230→235°C` (`0.6 mm`), Bed `75°C`, `Flow = 0.945 - 0.96`, `MVS = 18 - 22 mm³/s` on P1S (`26 - 30 mm³/s` on X2D), Part fan `25 - 50%` (`100%` on overhangs `>= 10%`, off first `1 - 3` layers), **Aux Fan MUST BE `0%` (OFF)** (`first_x_layer_fan_speed = "0"` on X2D too!), Exhaust `40%`, `Spiral/Slope Lift`, and explicit `M900` on P1S (`K0.036/0.035` on `0.4 mm`, `K0.025/0.024` on `0.6 mm`). Avoid `0.08 mm` layer height on PETG; let PEI cool `< 40°C` before detaching large flat panels.
   - **ELEGOO ASA / ABS (`profiles/elegoo_asa_abs.json`)**: Nozzle `260→265°C`, Bed `100°C`, **`65°C` active chamber on X2D** (or 15-min bed heat-soak on P1S), **Aux Fan `0%`**.

3. **AMS Safety, Cardboard Spools & Humidity Scale (`1..5 -> Grade E..A`)**:
   - **NEVER** load flexible `TPU` (`profiles/elegoo_tpu_95a.json`) into the AMS (use external rear spool holder on P1S or Direct Drive Nozzle 1 on X2D).
   - DeepLee and ELEGOO ship on **cardboard spools** without RFID: fit snap-on plastic rim rings before loading into enclosed AMS / AMS 2 Pro to prevent roller slip and paper dust.
   - Check `ams_humidity` via `python scripts/bambu_p1s_client.py status [--printer p1s|x2d]`: `5 = Grade A` (dry) .. `3 = Grade C` (`RH <= 20%`) .. `2 = Grade D` (wet), `1 = Grade E` (very wet). Require `Index >= 3` (`Grade A-C`) for PETG/ASA; warn if `Index <= 2` (`Grade D-E`) to dry at `65°C` for `6-8 h`. **NEVER** run AMS drying `> 50°C` while any PLA spool is loaded in the same AMS unit.

4. **Credentials Hygiene**:
   - Load `BAMBU_*` (P1S), `BAMBU_X2D_*` (X2D), and `DEFAULT_PRINTER` exclusively from git-ignored `.env` (never hardcode credentials in markdown or source files).
