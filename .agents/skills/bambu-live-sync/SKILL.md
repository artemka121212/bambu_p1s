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
   # ONLY after explicit user confirmation:
   python scripts\bambu_p1s_client.py start-print --file "part.gcode.3mf" --ams-mapping 0 --confirm-user-approved
   ```
   *(Note: MQTT control/start-print on newer P1S firmware requires **LAN Only Mode + Developer Mode**.)*
5. **AMS 2 Pro / AMS HT Remote Filament Drying (`dry` / `dry-stop`)**:
   When the user asks to start or stop AMS drying in chat (e.g., "запусти сушку в АМС", "включи сушку для PETG на 6 часов"), check `status` first and verify `gcode_state` is idle (`IDLE`/`FINISH`/`FAILED`) and `tray_now == "255"` (unloaded, required for spool rotation) unless `--no-rotate` is explicitly requested:
   ```powershell
   # Preset-based start (pla=50°C/4h, petg=65°C/6h, tpu=55°C/6h, abs/asa=65°C/6h, pa=65°C/8h):
   python scripts\bambu_p1s_client.py dry --preset petg --confirm-user-approved
   # Custom temperature (45-85°C, AMS 2 Pro max 65°C) & duration (1-24h):
   python scripts\bambu_p1s_client.py dry --temp 60 --hours 4 --cooling-temp 45 --confirm-user-approved
   # Stop active drying cycle:
   python scripts\bambu_p1s_client.py dry-stop --confirm-user-approved
   ```
   Requires **LAN Only Mode + Developer Mode** and the external 24V AMS power adapter. Full user reference: [ams_drying/README.md](..\..\..\ams_drying\README.md).
6. **3MF Plate Inspector, Preflight Check & Local MQTT `Skip Objects`**:
   ```powershell
   # Inspect objects (identify_id), filaments & estimated grams inside a .3mf / .gcode.3mf:
   python scripts\bambu_p1s_client.py inspect-3mf --file "plate.gcode.3mf"
   # Preflight check (printer idle, AMS material match, humidity >= 3, remaining spool weight):
   python scripts\bambu_p1s_client.py preflight --file "plate.gcode.3mf" --ams-mapping 0
   # Skip a failed object mid-print over local MQTT without Bambu Cloud (requires explicit confirmation):
   python scripts\bambu_p1s_client.py skip --file "plate.gcode.3mf" --names "part_2" --confirm-user-approved
   ```
