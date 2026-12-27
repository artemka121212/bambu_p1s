---
name: bambu-live-sync
description: >-
  Live telemetry, AMS spool, calibrated K-factor (`cali_idx`), & humidity grade (`1..5 -> E..A`)
  inspection, chamber camera snapshots, `.3mf` inspection, offline failure checking, and local
  spool budgeting for Bambu Lab P1S (compatible alongside Bambu Handy).
---

# Bambu Lab P1S Live Sync, Camera & Telemetry Skill

Interacts with the local Bambu Lab P1S via [bambu_p1s_client.py](..\..\..\scripts\bambu_p1s_client.py).

## Security & Credentials Configuration
Connection parameters (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE` for P1S; `BAMBU_X2D_IP`, `BAMBU_X2D_SERIAL`, `BAMBU_X2D_ACCESS_CODE` for X2D; `DEFAULT_PRINTER=p1s`) are loaded automatically from `.env` (git-ignored; see [.env.example](..\..\..\.env.example)). Never hardcode printer credentials in scripts or markdown files. Pass `--printer x2d` to target X2D (dual-nozzle telemetry, RTSPS camera, `120 °C` bed / `65 °C` active chamber `preheat --chamber-temp 65`, and separate `profiles/spools_x2d.json` ledger with `bowden` slot support).

## Hardware-First Protocol

1. **Inspect loaded AMS spools & PA calibration status**:
   ```powershell
   python scripts\bambu_p1s_client.py ams
   ```
   When `cali_idx == -1` (`k_calibrated == false`), P1S reports a firmware placeholder `k_factor = 0.02`. Do not let uncalibrated `0.02` override calibrated profile values (`0.035` on `0.4 mm` / `0.024` on `0.6 mm` for Black PETG-HF).
2. **Read full printer, chamber & AMS humidity telemetry**:
   ```powershell
   python scripts\bambu_p1s_client.py status
   ```
   AMS humidity scale: **`5 = Grade A` (Dry)** .. **`3 = Grade C` (`RH <= 20%`)** .. **`2 = Grade D` (Wet)**, **`1 = Grade E` (Very Wet)**. Warn when `ams_humidity <= 2` while PETG is loaded (`65°C`, `6–8 h`; never dry `> 50°C` while PLA is loaded in the same AMS unit).
3. **Preflight Chamber Camera Check & SD Card Listing (Implicit FTPS 990)**:
   ```powershell
   python scripts\bambu_p1s_client.py camera --out "work\cam_checks\p1s_bed_check.jpg"
   python scripts\bambu_p1s_client.py ls
   ```
   Inspect the camera snapshot via `read_file` to verify the Textured PEI build plate is completely clear before remote printing.
4. **3MF Plate Inspector & Nozzle-Guarded Preflight**:
   ```powershell
   # Inspect objects, nozzle_diameter, filaments & grams inside a .3mf / .gcode.3mf:
   python scripts\bambu_p1s_client.py inspect-3mf --file "plate.gcode.3mf"
   # Preflight check (idle state, installed vs .3mf nozzle guard, AMS material match, humidity >= 3, RFID or Spool Ledger weight):
   python scripts\bambu_p1s_client.py preflight --file "plate.gcode.3mf" --ams-mapping 0
   ```
5. **Closed-Loop Print Watcher, Offline Vision Check & Spool Ledger**:
   ```powershell
   # Watch print progress, HMS alerts, M400 pauses, local offline spaghetti guard, auto spool-ledger deduction & PEI <40°C alert:
   python scripts\bambu_p1s_client.py watch --file "output\part.gcode.3mf" --ams-mapping 0 --snapshot-first-layer --spaghetti-watch
   # Standalone offline camera frame check (OpenCV or optional SPAGHETTI_ONNX_MODEL):
   python scripts\bambu_p1s_client.py check-frame --file "work\cam_checks\p1s_bed_check.jpg"
   # Local Spool Ledger for non-RFID spools + multi-plate budget + print history + OpenTag3D NFC JSON + optional Spoolman sync:
   python scripts\spool_ledger.py set --slot 2 --profile petg_rapid_bs29 --weight 1000 --status loaded
   python scripts\spool_ledger.py list
   python scripts\spool_ledger.py history
   python scripts\spool_ledger.py export-opentag3d --slot 2
   python scripts\spool_ledger.py check-budget --slot 2 --files plate1.gcode.3mf plate2.gcode.3mf
   python scripts\spool_ledger.py sync-spoolman
   ```
   *(Note: Print dispatch, pause/resume, upload, speed changes, and AMS drying require explicit `--confirm-user-approved` confirmation and LAN-Only + Developer Mode; in cloud mode, operate print dispatch via Bambu Handy.)*
