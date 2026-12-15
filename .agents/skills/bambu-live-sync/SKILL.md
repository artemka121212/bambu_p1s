---
name: bambu-live-sync
description: >-
  Live telemetry, AMS spool, calibrated K-factor (`cali_idx`), & humidity grade (`1..5 -> E..A`)
  inspection, Implicit FTPS (990) SD upload/listing, RTSP chamber camera preflight, and
  confirmation-gated print control for Bambu Lab P1S via MQTT (8883) and FTPS (990).
---

# Bambu Lab P1S Live Sync, Camera & Telemetry Skill

Interacts with the local Bambu Lab P1S via [bambu_p1s_client.py](..\..\..\scripts\bambu_p1s_client.py).

## Security & Credentials Configuration
Connection parameters (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`) are loaded automatically from `.env` (git-ignored; see [.env.example](..\..\..\.env.example)). Never hardcode printer credentials in scripts or markdown files.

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
   AMS humidity scale: **`5 = Grade A` (Dry)** .. **`3 = Grade C` (`RH <= 20%`)** .. **`2 = Grade D` (Wet)**, **`1 = Grade E` (Very Wet)**. Warn when `ams_humidity <= 2` while PETG is loaded (`65°C`, `4–6 h`).
3. **Preflight Chamber Camera Check & SD Card Listing (Implicit FTPS 990)**:
   ```powershell
   python scripts\bambu_p1s_client.py camera --out "output\renders\p1s_bed_check.jpg"
   python scripts\bambu_p1s_client.py ls
   ```
   Inspect the camera snapshot via `read_file` to verify the Textured PEI build plate is completely clear before remote printing.
4. **Upload & Confirmation-Gated Remote Print Start**:
   ```powershell
   python scripts\bambu_p1s_client.py upload --file "output\part.gcode.3mf"
   # ONLY after explicit user confirmation (supports --plate, --no-bed-leveling, --timelapse, --external-spool):
   python scripts\bambu_p1s_client.py start-print --file "part.gcode.3mf" --ams-mapping 0 --plate 1 --confirm-user-approved
   ```
   *(Note: MQTT control/start-print on newer P1S firmware requires **LAN Only Mode + Developer Mode**.)*
5. **AMS 2 Pro / AMS HT Remote Filament Drying (`dry` / `dry-stop`)**:
   When the user asks to start or stop AMS drying in chat (e.g., "start AMS drying", "dry PETG for 6 hours"), check `status` first and verify `gcode_state` is idle (`IDLE`/`FINISH`/`FAILED`) and `tray_now == "255"` (unloaded, required for spool rotation) unless `--auto-unload` or `--no-rotate` is explicitly requested:
   ```powershell
   # Preset-based start (pla=50°C/4h, petg=65°C/6h, tpu=55°C/6h, abs/asa=65°C/6h, pa=65°C/8h):
   python scripts\bambu_p1s_client.py dry --preset petg --auto-unload --confirm-user-approved
   # Custom temperature (45-85°C, AMS 2 Pro max 65°C) & duration (1-24h):
   python scripts\bambu_p1s_client.py dry --temp 60 --hours 4 --cooling-temp 45 --confirm-user-approved
   # Stop active drying cycle:
   python scripts\bambu_p1s_client.py dry-stop --confirm-user-approved
   ```
   Requires **LAN Only Mode + Developer Mode** and the external 24V AMS power adapter. Full user reference: [ams_drying/README.md](..\..\..\ams_drying\README.md).
6. **3MF Plate Inspector, Nozzle-Guarded Preflight & Local MQTT `Skip Objects`**:
   ```powershell
   # Inspect objects (identify_id), nozzle_diameter, filaments & grams inside a .3mf / .gcode.3mf:
   python scripts\bambu_p1s_client.py inspect-3mf --file "plate.gcode.3mf"
   # Preflight check (idle state, installed vs .3mf nozzle guard, AMS material match, humidity >= 3, RFID or Spool Ledger weight):
   python scripts\bambu_p1s_client.py preflight --file "plate.gcode.3mf" --ams-mapping 0
   # Skip a failed object mid-print over local MQTT without Bambu Cloud (requires explicit confirmation):
   python scripts\bambu_p1s_client.py skip --file "plate.gcode.3mf" --names "part_2" --confirm-user-approved
   ```
7. **Live Controls, SD Cleanup, Spool Ledger & Closed-Loop Print Watcher**:
   ```powershell
   # Speed mode, filament unload/load, bounded bed/chamber preheat:
   python scripts\bambu_p1s_client.py speed --speed silent
   python scripts\bambu_p1s_client.py unload --wait-unload 90 --confirm-user-approved
   python scripts\bambu_p1s_client.py preheat --bed-temp 75 --nozzle-temp 0 --confirm-user-approved
   # SD card cleanup (dry-run by default; add --apply --confirm-user-approved to delete older files):
   python scripts\bambu_p1s_client.py sd-cleanup --keep-latest 10
   # Watch print progress, HMS alerts, M400 pauses, local offline spaghetti guard, auto spool-ledger deduction & PEI <40°C alert:
   python scripts\bambu_p1s_client.py watch --file "output\part.gcode.3mf" --ams-mapping 0 --snapshot-first-layer --spaghetti-watch
   # Standalone offline camera frame check (OpenCV or optional SPAGHETTI_ONNX_MODEL):
   python scripts\bambu_p1s_client.py check-frame --file "output\renders\p1s_bed_check.jpg"
   # Local Spool Ledger for non-RFID spools + multi-plate budget + print history + OpenTag3D NFC JSON:
   python scripts\spool_ledger.py set --slot 2 --profile petg_rapid_bs29 --weight 1000 --status loaded
   python scripts\spool_ledger.py set --slot 1 --profile petg_rapid_bs29 --weight 1000 --status unloaded
   python scripts\spool_ledger.py list
   python scripts\spool_ledger.py history
   python scripts\spool_ledger.py export-opentag3d --slot 2
   python scripts\spool_ledger.py check-budget --slot 2 --files plate2.gcode.3mf plate4.gcode.3mf
   ```
