"""
Bambu Lab P1S MQTT, Implicit FTPS & Chamber Camera Client
--------------------------------------------------------
Provides live telemetry, AMS filament tracking, humidity safety warnings,
Implicit FTPS (port 990) SD card listing/upload, RTSP chamber camera snapshot,
light/print controls, and confirmation-gated remote print start for Bambu Lab P1S.
Reads BAMBU_IP, BAMBU_SERIAL, and BAMBU_ACCESS_CODE from .env or environment.
"""

import argparse
import ftplib
import json
import os
import socket
import ssl
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
import paho.mqtt.client as mqtt

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

DEFAULT_IP = os.getenv("BAMBU_IP", "")
DEFAULT_SERIAL = os.getenv("BAMBU_SERIAL", "")
DEFAULT_ACCESS_CODE = os.getenv("BAMBU_ACCESS_CODE", "")
MQTT_PORT = 8883
FTPS_PORT = 990
CAMERA_PORT = int(os.getenv("BAMBU_CAMERA_PORT", "322"))
MQTT_USER = "bblp"

# Bambu Lab MQTT AMS humidity index scale: 5 = driest (Grade A), 1 = wettest (Grade E)
AMS_HUMIDITY_GRADES = {
    5: "Grade A (Dry)",
    4: "Grade B (Dry)",
    3: "Grade C (Moderate, RH<=20%)",
    2: "Grade D (Wet)",
    1: "Grade E (Very Wet)",
}

# Recommended AMS 2 Pro drying presets (<= 65°C hardware cap on AMS 2 Pro)
DRYING_PRESETS = {
    "pla": {"temp": 50, "cooling_temp": 40, "hours": 4},
    "petg": {"temp": 65, "cooling_temp": 45, "hours": 6},
    "tpu": {"temp": 55, "cooling_temp": 40, "hours": 6},
    "abs": {"temp": 65, "cooling_temp": 45, "hours": 6},
    "asa": {"temp": 65, "cooling_temp": 45, "hours": 6},
    "pa": {"temp": 65, "cooling_temp": 45, "hours": 8},
}


def inspect_3mf_plate(path_to_3mf: str, plate_index: int = 1) -> dict:
    """
    Inspects a sliced .gcode.3mf or unsliced .3mf archive to extract printable objects
    (including identify_id for local MQTT skip_objects), required filaments, and time/weight estimates.
    """
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF archive not found: {src}")

    with zipfile.ZipFile(src, "r") as zf:
        names = set(zf.namelist())
        if "Metadata/slice_info.config" in names:
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
            plates = root.findall("plate")
            if plates:
                target_plate = None
                for pl in plates:
                    idx_val = None
                    for md in pl.findall("metadata"):
                        if md.attrib.get("key") == "index":
                            idx_val = md.attrib.get("value")
                            break
                    if idx_val == str(plate_index):
                        target_plate = pl
                        break
                if target_plate is None:
                    target_plate = plates[0]

                objects = []
                filaments = []
                prediction_sec = 0.0
                weight_g = 0.0
                for md in target_plate.findall("metadata"):
                    k = md.attrib.get("key")
                    v = md.attrib.get("value", "")
                    if k == "prediction":
                        try:
                            prediction_sec = float(v)
                        except ValueError:
                            pass
                    elif k == "weight":
                        try:
                            weight_g = float(v)
                        except ValueError:
                            pass
                for obj in target_plate.findall("object"):
                    raw_id = obj.attrib.get("identify_id")
                    try:
                        obj_id = int(raw_id) if raw_id is not None else None
                    except ValueError:
                        obj_id = None
                    objects.append({
                        "identify_id": obj_id,
                        "name": obj.attrib.get("name", f"object_{obj_id}"),
                        "skipped": str(obj.attrib.get("skipped", "false")).lower() == "true",
                    })
                for fil in target_plate.findall("filament"):
                    try:
                        used_g = float(fil.attrib.get("used_g", 0.0))
                    except ValueError:
                        used_g = 0.0
                    try:
                        used_m = float(fil.attrib.get("used_m", 0.0))
                    except ValueError:
                        used_m = 0.0
                    try:
                        fid = int(fil.attrib.get("id", 0))
                    except ValueError:
                        fid = 0
                    filaments.append({
                        "id": fid,
                        "type": fil.attrib.get("type", "Unknown"),
                        "color": fil.attrib.get("color", ""),
                        "used_g": round(used_g, 2),
                        "used_m": round(used_m, 2),
                    })
                if weight_g <= 0.0 and filaments:
                    weight_g = round(sum(f["used_g"] for f in filaments), 2)

                return {
                    "file": str(src),
                    "sliced": True,
                    "plate_index": plate_index,
                    "prediction_sec": round(prediction_sec, 1),
                    "prediction_min": round(prediction_sec / 60.0, 1),
                    "weight_g": round(weight_g, 2),
                    "objects": objects,
                    "filaments": filaments,
                }

        objects = []
        if "Metadata/model_settings.config" in names:
            ms_root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            id_map = {}
            for pl in ms_root.findall("plate"):
                for mi in pl.findall("model_instance"):
                    oid_m = ident_m = None
                    for md in mi.findall("metadata"):
                        if md.attrib.get("key") == "object_id":
                            oid_m = md.attrib.get("value")
                        elif md.attrib.get("key") == "identify_id":
                            ident_m = md.attrib.get("value")
                    if oid_m and ident_m and ident_m.isdigit():
                        id_map[oid_m] = int(ident_m)
            for obj in ms_root.findall("object"):
                raw_id = obj.attrib.get("id")
                name = None
                extruder = None
                for md in obj.findall("metadata"):
                    if md.attrib.get("key") == "name":
                        name = md.attrib.get("value")
                    elif md.attrib.get("key") == "extruder":
                        extruder = md.attrib.get("value")
                try:
                    oid = id_map.get(raw_id, int(raw_id) if raw_id is not None else None)
                except ValueError:
                    oid = None
                objects.append({
                    "identify_id": oid,
                    "name": name or f"object_{oid}",
                    "extruder": int(extruder) if extruder and extruder.isdigit() else 1,
                    "skipped": False,
                })
        return {
            "file": str(src),
            "sliced": False,
            "plate_index": plate_index,
            "prediction_sec": 0.0,
            "prediction_min": 0.0,
            "weight_g": 0.0,
            "objects": objects,
            "filaments": [],
        }


class ImplicitFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS subclass wrapping the socket immediately upon connection + reusing TLS session on data port."""

    def connect(self, host="", port=FTPS_PORT, timeout=-1):
        if host != "":
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -1:
            self.timeout = timeout
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.af = self.sock.family
        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            session = getattr(self.sock, "session", None)
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=session)
        return conn, size


class BambuP1SClient:
    def __init__(self, ip=None, serial=None, access_code=None):
        self.ip = ip or DEFAULT_IP
        self.serial = serial or DEFAULT_SERIAL
        self.access_code = access_code or DEFAULT_ACCESS_CODE
        self.last_report = {}
        self.connected = False
        self._seq = 0

        if not self.ip or not self.serial or not self.access_code:
            raise ValueError(
                "Missing Bambu Lab P1S credentials (BAMBU_IP, BAMBU_SERIAL, BAMBU_ACCESS_CODE). "
                "Configure them in d:\\AI\\3d\\.env (see .env.example)."
            )

    def _next_seq(self) -> str:
        self._seq = (self._seq + 1) % 100000
        return str(self._seq)

    def _create_mqtt_client(self):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"p1s_client_{int(time.time())}")
        client.username_pw_set(MQTT_USER, self.access_code)
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
        return client

    def _publish_mqtt_command(self, payload: dict, timeout: float = 5.0, ack_wait: float = 1.5) -> bool:
        self._last_cmd_ack = None
        client = self._create_mqtt_client()
        connected = {"ok": False}

        top_key = next(iter(payload.keys()), None)
        cmd_body = payload.get(top_key, {}) if isinstance(payload, dict) and top_key else {}
        expected_seq = str(cmd_body.get("sequence_id", ""))
        expected_cmd = cmd_body.get("command", "")

        def on_connect(c, userdata, flags, rc, properties=None):
            if rc == 0:
                c.subscribe(f"device/{self.serial}/report")
                connected["ok"] = True

        def on_message(c, userdata, msg):
            try:
                data = json.loads(msg.payload.decode("utf-8"))
                body = data.get(top_key) if top_key else None
                if isinstance(body, dict) and (
                    (expected_seq and str(body.get("sequence_id", "")) == expected_seq)
                    or (expected_cmd and body.get("command") == expected_cmd and "err_code" in body)
                ):
                    self._last_cmd_ack = body
            except Exception:
                pass

        client.on_connect = on_connect
        client.on_message = on_message
        try:
            client.connect(self.ip, MQTT_PORT, 10)
            client.loop_start()
            t0 = time.time()
            while not connected["ok"] and time.time() - t0 < timeout:
                time.sleep(0.05)
            if not connected["ok"]:
                return False
            info = client.publish(f"device/{self.serial}/request", json.dumps(payload), qos=0)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                return False
            if ack_wait > 0:
                t1 = time.time()
                while self._last_cmd_ack is None and time.time() - t1 < ack_wait:
                    time.sleep(0.05)
            return True
        finally:
            try:
                client.disconnect()
            except Exception:
                pass
            client.loop_stop()

    def _get_ftps(self, timeout: float = 15.0) -> ImplicitFTP_TLS:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        ftps = ImplicitFTP_TLS(context=ssl_ctx, timeout=timeout)
        ftps.connect(self.ip, FTPS_PORT, timeout=timeout)
        ftps.login(MQTT_USER, self.access_code)
        ftps.prot_p()
        return ftps

    def get_status(self, timeout=4.0):
        """Fetch latest telemetry snapshot from printer."""
        client = self._create_mqtt_client()
        result = {}

        def on_connect(c, userdata, flags, rc, properties=None):
            if rc == 0:
                self.connected = True
                c.subscribe(f"device/{self.serial}/report")
                req = {"pushing": {"sequence_id": self._next_seq(), "command": "pushall"}}
                c.publish(f"device/{self.serial}/request", json.dumps(req))

        def on_message(c, userdata, msg):
            try:
                payload = json.loads(msg.payload.decode("utf-8"))
                if "print" in payload:
                    result.update(payload["print"])
            except Exception as e:
                print(f"[!] MQTT decode error: {e}", file=sys.stderr)

        client.on_connect = on_connect
        client.on_message = on_message

        try:
            client.connect(self.ip, MQTT_PORT, 10)
            client.loop_start()
            start = time.time()
            while time.time() - start < timeout:
                if len(result) > 10:
                    break
                time.sleep(0.2)
        finally:
            client.loop_stop()
            client.disconnect()

        self.last_report = result
        return result

    def get_formatted_summary(self, status=None):
        """Return structured status dictionary (with backwards-compatible keys)."""
        if status is None:
            status = self.get_status()

        ams_data = status.get("ams", {})
        ams_list = ams_data.get("ams", [])
        trays = []
        humidity_idx = ams_list[0].get("humidity", "Unknown") if ams_list else "No AMS"
        humidity_rh_raw = ams_list[0].get("humidity_raw") if ams_list else None
        ams_dry_time_min = int(ams_list[0].get("dry_time", 0) or 0) if ams_list else 0
        ams_unit_id = int(ams_list[0].get("id", 0)) if ams_list and str(ams_list[0].get("id", "")).isdigit() else 0
        tray_now = str(ams_data.get("tray_now", "255"))
        humidity_grade = "Unknown"

        try:
            humidity_grade = AMS_HUMIDITY_GRADES.get(int(humidity_idx), f"Index {humidity_idx}")
        except (ValueError, TypeError):
            pass

        if ams_list:
            unit = ams_list[0]
            for t in unit.get("tray", []):
                t_id = t.get("id")
                tray_type = t.get("tray_type", "Empty")
                sub_brand = t.get("tray_sub_brands", "")
                tray_info_idx = t.get("tray_info_idx", "")
                color = t.get("tray_color", "")
                k_val = t.get("k", 0.0)
                cali_idx = int(t.get("cali_idx", -1)) if t.get("cali_idx") is not None else -1
                remain = t.get("remain", -1)
                t_min = t.get("nozzle_temp_min", 0)
                t_max = t.get("nozzle_temp_max", 0)

                trays.append({
                    "slot": int(t_id) + 1 if t_id is not None else "?",
                    "material": f"{tray_type} {sub_brand}".strip() if tray_type else "Empty",
                    "tray_type": tray_type or "Empty",
                    "tray_info_idx": tray_info_idx,
                    "color_hex": f"#{color[:6]}" if color else "#FFFFFF",
                    "remaining_pct": f"{remain}%" if remain >= 0 else "Unknown / RFID absent",
                    "k_factor": round(float(k_val), 4) if k_val else 0.0,
                    "cali_idx": cali_idx,
                    "k_calibrated": cali_idx >= 0,
                    "temp_range": f"{t_min}-{t_max}°C" if t_min else "N/A"
                })

        warnings = []
        try:
            hum_int = int(humidity_idx)
            if 1 <= hum_int <= 2 and any("PETG" in s["material"].upper() for s in trays):
                warnings.append(
                    f"AMS humidity index is {hum_int}/5 ({humidity_grade}) with PETG loaded — "
                    "dry spool at 65°C for 4-6h or recharge desiccant before printing."
                )
        except (ValueError, TypeError):
            pass

        summary = {
            "printer": "Bambu Lab P1S",
            "state": status.get("gcode_state", "IDLE"),
            "current_task": status.get("subtask_name", "None"),
            "progress_percent": status.get("mc_percent", 0),
            "remaining_time_minutes": status.get("mc_remaining_time", 0),
            "temperatures": {
                "nozzle_actual": status.get("nozzle_temper", 0),
                "nozzle_target": status.get("nozzle_target_temper", 0),
                "bed_actual": status.get("bed_temper", 0),
                "bed_target": status.get("bed_target_temper", 0),
                "chamber": status.get("chamber_temper", 0)
            },
            "fans": {
                "part_cooling": status.get("cooling_fan_speed", "0"),
                "heatbreak": status.get("heatbreak_fan_speed", "0"),
                "auxiliary": status.get("big_fan1_speed", "0"),
                "exhaust": status.get("big_fan2_speed", "0")
            },
            "ams_humidity": humidity_idx,
            "ams_humidity_grade": humidity_grade,
            "ams_humidity_rh_pct": f"{humidity_rh_raw}%" if humidity_rh_raw not in (None, "") else "N/A",
            "ams_temp": ams_list[0].get("temp", "Unknown") if ams_list else "No AMS",
            "ams_dry_time_min": ams_dry_time_min,
            "ams_drying_active": ams_dry_time_min > 0,
            "ams_tray_now": tray_now,
            "ams_unit_id": ams_unit_id,
            "ams_slots": trays,
            "ams_spools": trays,
            "warnings": warnings,
            "wifi_signal": status.get("wifi_signal", "N/A")
        }
        return summary

    def list_sd_files(self, directory: str = "/") -> list[dict]:
        """Lists files on the printer's MicroSD card via Implicit FTPS (port 990)."""
        ftps = self._get_ftps()
        results = []
        try:
            ftps.cwd(directory)
            lines = []
            ftps.retrlines("LIST", lines.append)
            for line in lines:
                parts = line.split(maxsplit=8)
                if len(parts) >= 9:
                    results.append({
                        "name": parts[8],
                        "is_dir": line.startswith("d"),
                        "size_bytes": int(parts[4]) if parts[4].isdigit() else 0,
                    })
                else:
                    results.append({"raw": line})
            return results
        finally:
            try:
                ftps.quit()
            except Exception:
                pass

    def upload_file_ftps(self, local_path, remote_filename=None):
        """Uploads a .gcode.3mf or .3mf file directly to P1S SD Card root via Implicit FTPS (port 990)."""
        if not os.path.exists(local_path):
            raise FileNotFoundError(f"Local file not found: {local_path}")

        if remote_filename is None:
            remote_filename = os.path.basename(local_path)
        if not remote_filename.startswith("/"):
            remote_filename = f"/{remote_filename}"

        print(f"[*] Uploading {local_path} to P1S Implicit FTPS as {remote_filename}...")
        ftps = self._get_ftps()
        try:
            with open(local_path, "rb") as f:
                ftps.storbinary(f"STOR {remote_filename}", f, blocksize=65536)
        finally:
            try:
                ftps.quit()
            except Exception:
                pass

        print(f"[+] Successfully uploaded {remote_filename} to Bambu P1S SD card!")
        return True

    def capture_camera_frame(self, output_path: str = None) -> dict:
        """Captures a live JPEG frame from the P1S RTSP chamber camera (ports 322 / 554)."""
        import cv2

        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|tls_verify;0"
        urls = [
            f"rtsps://bblp:{self.access_code}@{self.ip}:{CAMERA_PORT}/streaming/live/1",
            f"rtsps://bblp:{self.access_code}@{self.ip}:554/streaming/live/1",
        ]
        cap = None
        for u in urls:
            c = cv2.VideoCapture(u, cv2.CAP_FFMPEG)
            if c.isOpened():
                cap = c
                break
            c.release()

        if cap is None:
            return {
                "success": False,
                "error": f"Failed to open RTSP stream on {self.ip} (ports {CAMERA_PORT}/554). Verify LAN/Developer Mode & camera.",
            }

        ret, frame = False, None
        for _ in range(5):
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.1)
        cap.release()

        if not ret or frame is None:
            return {"success": False, "error": "Could not read frame from P1S RTSP camera."}

        if not output_path:
            out_dir = Path(__file__).resolve().parent.parent / "output" / "renders"
            out_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(out_dir / f"p1s_camera_{time.strftime('%Y%m%d_%H%M%S')}.jpg")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(output_path, frame)
        h, w = frame.shape[:2]
        return {"success": True, "saved_to": output_path, "width": w, "height": h}

    def set_chamber_light(self, state: str) -> bool:
        """Turns P1S chamber LED 'on' or 'off'."""
        mode = "on" if str(state).lower() in ("on", "1", "true") else "off"
        payload = {
            "system": {
                "sequence_id": self._next_seq(),
                "command": "ledctrl",
                "led_node": "chamber_light",
                "led_mode": mode,
            }
        }
        return self._publish_mqtt_command(payload)

    def control_print(self, action: str) -> bool:
        """Pauses, resumes, or stops the active print ('pause' | 'resume' | 'stop')."""
        act = action.lower().strip()
        if act not in ("pause", "resume", "stop"):
            raise ValueError("action must be 'pause', 'resume', or 'stop'")
        payload = {"print": {"sequence_id": self._next_seq(), "command": act}}
        return self._publish_mqtt_command(payload)

    def start_print(
        self,
        filename_on_sd: str,
        confirmed_by_user: bool = False,
        plate_index: int = 1,
        bed_type: str = "textured_plate",
        timelapse: bool = False,
        bed_leveling: bool = True,
        flow_cali: bool = False,
        vibration_cali: bool = False,
        use_ams: bool = True,
        ams_mapping: list[int] = None,
    ) -> bool:
        """
        Starts a print from the P1S SD card over MQTT.
        SAFETY GATE: Raises PermissionError unless confirmed_by_user=True is explicitly supplied.
        """
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: Physical print start blocked unless confirmed_by_user=True "
                "after verifying the PEI bed is clear and AMS spools match."
            )

        if not filename_on_sd.startswith("/"):
            filename_on_sd = f"/{filename_on_sd}"

        if filename_on_sd.lower().endswith(".3mf"):
            payload = {
                "print": {
                    "sequence_id": self._next_seq(),
                    "command": "project_file",
                    "param": f"Metadata/plate_{plate_index}.gcode",
                    "subtask_name": filename_on_sd.split("/")[-1],
                    "url": f"ftp://{filename_on_sd}",
                    "bed_type": bed_type,
                    "timelapse": timelapse,
                    "bed_leveling": bed_leveling,
                    "flow_cali": flow_cali,
                    "vibration_cali": vibration_cali,
                    "use_ams": use_ams,
                    "ams_mapping": ams_mapping if ams_mapping is not None else [0],
                }
            }
        else:
            payload = {
                "print": {
                    "sequence_id": self._next_seq(),
                    "command": "gcode_file",
                    "param": filename_on_sd,
                }
            }
        return self._publish_mqtt_command(payload)

    def _build_drying_payload(
        self,
        ams_id: int,
        mode: int,
        temp: int,
        cooling_temp: int,
        duration_hours: int,
        rotate_tray: bool,
    ) -> dict:
        return {
            "print": {
                "sequence_id": self._next_seq(),
                "ams_id": int(ams_id),
                "command": "ams_filament_drying",
                "mode": int(mode),
                "temp": int(temp),
                "cooling_temp": int(cooling_temp),
                "duration": int(duration_hours),
                "humidity": 0,
                "rotate_tray": bool(rotate_tray),
            }
        }

    def start_drying(
        self,
        temp: int = 65,
        duration_hours: int = 6,
        cooling_temp: int = 45,
        rotate_tray: bool = True,
        ams_id: int = 0,
        confirmed_by_user: bool = False,
        skip_precheck: bool = False,
        verify_after_sec: float = 2.0,
    ) -> dict:
        """
        Starts filament drying on an AMS 2 Pro / AMS HT unit over local MQTT.
        Requires LAN Only + Developer Mode and an external 24V AMS power adapter.
        """
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: AMS drying start blocked unless confirmed_by_user=True."
            )

        temp_i = int(temp)
        cool_i = int(cooling_temp)
        hours_i = int(duration_hours)
        if not (45 <= temp_i <= 85):
            raise ValueError("temp must be between 45 and 85 °C (AMS 2 Pro max is 65 °C)")
        if not (30 <= cool_i <= temp_i):
            raise ValueError("cooling_temp must be between 30 °C and target temp")
        if not (1 <= hours_i <= 24):
            raise ValueError("duration_hours must be an integer between 1 and 24")

        if not skip_precheck:
            st = self.get_status(timeout=4.0)
            if not st:
                raise RuntimeError("Printer telemetry unreachable; verify P1S is online in LAN mode.")
            gcode_state = str(st.get("gcode_state", "")).upper()
            if gcode_state in ("RUNNING", "PAUSE", "PREPARE"):
                raise RuntimeError(
                    f"Cannot start AMS drying while printer state is '{gcode_state}'."
                )
            ams_data = st.get("ams", {})
            ams_list = ams_data.get("ams", [])
            if not ams_list:
                raise RuntimeError("No AMS unit reported in printer telemetry.")
            tray_now = str(ams_data.get("tray_now", "255"))
            if rotate_tray and tray_now != "255":
                raise RuntimeError(
                    f"Filament is currently loaded (tray_now={tray_now}). "
                    "Unload filament before drying with tray rotation, or pass --no-rotate."
                )

        payload = self._build_drying_payload(
            ams_id=ams_id,
            mode=1,
            temp=temp_i,
            cooling_temp=cool_i,
            duration_hours=hours_i,
            rotate_tray=rotate_tray,
        )
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        result = {
            "sent": sent,
            "verified_active": False,
            "dry_time_min": 0,
            "ams_temp": None,
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
            "payload": payload,
        }
        if sent and not err_code and verify_after_sec > 0:
            time.sleep(verify_after_sec)
            post = self.get_formatted_summary()
            result["dry_time_min"] = post.get("ams_dry_time_min", 0)
            result["ams_temp"] = post.get("ams_temp")
            result["verified_active"] = bool(post.get("ams_drying_active"))
        return result

    @staticmethod
    def _format_mqtt_err(err_code) -> str:
        if err_code == 84033543:
            return (
                "err_code 84033543 (MQTT Command Verification Failed): "
                "enable LAN Only Mode + Developer Mode on the P1S touchscreen."
            )
        return f"Printer rejected MQTT command with err_code={err_code}."

    def stop_drying(
        self,
        ams_id: int = 0,
        confirmed_by_user: bool = False,
        verify_after_sec: float = 2.0,
    ) -> dict:
        """Stops an active filament drying cycle on AMS 2 Pro / AMS HT over local MQTT."""
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: AMS drying stop blocked unless confirmed_by_user=True."
            )

        payload = self._build_drying_payload(
            ams_id=ams_id,
            mode=0,
            temp=45,
            cooling_temp=45,
            duration_hours=0,
            rotate_tray=False,
        )
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        result = {
            "sent": sent,
            "verified_stopped": False,
            "dry_time_min": None,
            "ams_temp": None,
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
            "payload": payload,
        }
        if sent and not err_code and verify_after_sec > 0:
            time.sleep(verify_after_sec)
            post = self.get_formatted_summary()
            result["dry_time_min"] = post.get("ams_dry_time_min", 0)
            result["ams_temp"] = post.get("ams_temp")
            result["verified_stopped"] = not bool(post.get("ams_drying_active"))
        return result

    def skip_objects(self, object_ids: list[int], confirmed_by_user: bool = False) -> dict:
        """
        Skips one or more failed objects on the current print plate over local MQTT (OpenBambuAPI).
        SAFETY GATE: Raises PermissionError unless confirmed_by_user=True.
        """
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: skip_objects blocked unless confirmed_by_user=True."
            )
        clean_ids = [int(i) for i in (object_ids or [])]
        if not clean_ids:
            raise ValueError("object_ids must be a non-empty list of integer identify_id values.")

        payload = {
            "print": {
                "sequence_id": self._next_seq(),
                "command": "skip_objects",
                "obj_list": clean_ids,
            }
        }
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        return {
            "sent": sent,
            "obj_list": clean_ids,
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
            "payload": payload,
        }

    def preflight_check(
        self,
        path_to_3mf: str,
        ams_mapping: list[int] = None,
        plate_index: int = 1,
    ) -> dict:
        """
        Verifies P1S idle state, AMS material compatibility, humidity index (>=3 for hygroscopic materials),
        and estimated remaining spool weight against a target .3mf/.gcode.3mf before starting a print.
        """
        plate_info = inspect_3mf_plate(path_to_3mf, plate_index=plate_index)
        summary = self.get_formatted_summary()
        blockers = []
        warnings = list(summary.get("warnings", []))

        state = str(summary.get("state", "UNKNOWN")).upper()
        if state not in ("IDLE", "FINISH", "FAILED"):
            blockers.append(f"Printer is currently busy (state={state}).")

        ams_slots = summary.get("ams_slots", [])
        slot_by_idx = {
            (int(s["slot"]) - 1): s for s in ams_slots if str(s.get("slot")).isdigit()
        }
        req_filaments = plate_info.get("filaments", [])
        mapping = list(ams_mapping) if ams_mapping is not None else list(range(max(1, len(req_filaments))))

        hum_raw = summary.get("ams_humidity")
        try:
            hum_int = int(hum_raw)
        except (ValueError, TypeError):
            hum_int = None

        hygroscopic_types = ("PETG", "ABS", "ASA", "PA", "NYLON", "PC", "TPU")
        for idx, fil in enumerate(req_filaments):
            req_type = str(fil.get("type", "")).upper()
            req_g = float(fil.get("used_g", 0.0))
            slot_idx = mapping[idx] if idx < len(mapping) else 0
            slot = slot_by_idx.get(slot_idx)
            if not slot:
                blockers.append(f"Required filament #{idx + 1} ({req_type}) mapped to missing AMS slot {slot_idx + 1}.")
                continue

            loaded_mat = str(slot.get("material", "")).upper()
            loaded_type = str(slot.get("tray_type", "")).upper()
            if loaded_type == "EMPTY" or loaded_mat == "EMPTY":
                blockers.append(f"AMS Slot {slot_idx + 1} is empty (need {req_type}).")
                continue

            req_base = req_type.split("-")[0].split()[0] if req_type else ""
            if req_base and req_base not in loaded_mat and req_base not in loaded_type:
                blockers.append(
                    f"AMS Slot {slot_idx + 1} material mismatch: loaded '{slot.get('material')}', "
                    f"project requires '{fil.get('type')}'."
                )

            if any(h in req_type for h in hygroscopic_types) and hum_int is not None and hum_int <= 2:
                blockers.append(
                    f"AMS humidity too high (Index {hum_int}/5, {summary.get('ams_humidity_grade')}) "
                    f"for hygroscopic material '{fil.get('type')}'."
                )

            rem_str = str(slot.get("remaining_pct", ""))
            if rem_str.endswith("%") and rem_str[:-1].isdigit() and req_g > 0:
                rem_g = int(rem_str[:-1]) * 10.0
                if rem_g < req_g * 1.10:
                    warnings.append(
                        f"AMS Slot {slot_idx + 1} has ~{rem_g:.0f} g remaining ({rem_str}), "
                        f"while job needs {req_g:.1f} g (+10% safety margin)."
                    )

        return {
            "passed": len(blockers) == 0,
            "state": state,
            "ams_humidity": hum_raw,
            "ams_humidity_grade": summary.get("ams_humidity_grade"),
            "ams_mapping": mapping,
            "blockers": blockers,
            "warnings": warnings,
            "plate_info": plate_info,
            "ams_slots": ams_slots,
        }


def main():
    parser = argparse.ArgumentParser(description="Bambu Lab P1S CLI Tool")
    parser.add_argument(
        "command",
        choices=[
            "status", "ams", "json", "upload", "ls", "camera", "light",
            "control", "start-print", "dry", "dry-stop",
            "inspect-3mf", "skip", "preflight",
        ],
        help="Action to execute",
    )
    parser.add_argument("--file", help="Local file to upload or SD filename to start", default=None)
    parser.add_argument("--dir", default="/", help="SD directory for 'ls'")
    parser.add_argument("--out", default=None, help="Output image path for 'camera'")
    parser.add_argument("--state", choices=["on", "off"], default="on", help="State for 'light'")
    parser.add_argument("--action", choices=["pause", "resume", "stop"], default=None, help="Action for 'control'")
    parser.add_argument("--ams-mapping", default="0", help="Comma-separated 0-based AMS slot indices (e.g. 0,1)")
    parser.add_argument("--ids", default=None, help="Comma-separated object identify_id values for 'skip'")
    parser.add_argument("--names", default=None, help="Comma-separated object names to resolve from --file for 'skip'")
    parser.add_argument("--plate", type=int, default=1, help="Target plate index for 'inspect-3mf' / 'preflight'")
    parser.add_argument("--preset", choices=sorted(DRYING_PRESETS.keys()), default=None, help="Drying preset for 'dry'")
    parser.add_argument("--temp", type=int, default=None, help="Target AMS drying temperature in °C (45-85)")
    parser.add_argument("--cooling-temp", type=int, default=None, help="Post-drying cooling temperature in °C")
    parser.add_argument("--hours", type=int, default=None, help="Drying duration in integer hours (1-24)")
    parser.add_argument("--ams-id", type=int, default=0, help="Target AMS unit index (default: 0)")
    parser.add_argument("--no-rotate", action="store_true", help="Disable spool rotation during drying")
    parser.add_argument("--skip-precheck", action="store_true", help="Skip pre-dry printer state & tray_now check")
    parser.add_argument("--confirm-user-approved", action="store_true", help="Explicit confirmation flag required for start-print / dry / dry-stop / skip")
    parser.add_argument("--ip", default=None, help="Override Printer IP address")
    args = parser.parse_args()

    if args.command == "inspect-3mf":
        if not args.file:
            print("[!] Specify --file <project.3mf>", file=sys.stderr)
            sys.exit(1)
        info = inspect_3mf_plate(args.file, plate_index=args.plate)
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return

    client = BambuP1SClient(ip=args.ip)

    if args.command == "status":
        summ = client.get_formatted_summary()
        print("\n=== BAMBU LAB P1S TELEMETRY ===")
        print(f"Status:        {summ['state']}")
        print(f"Task:          {summ['current_task']}")
        print(f"Progress:      {summ['progress_percent']}% (Remaining: {summ['remaining_time_minutes']} min)")
        print(f"Nozzle Temp:   {summ['temperatures']['nozzle_actual']}°C (Target: {summ['temperatures']['nozzle_target']}°C)")
        print(f"Bed Temp:      {summ['temperatures']['bed_actual']}°C (Target: {summ['temperatures']['bed_target']}°C)")
        print(f"Chamber Temp:  {summ['temperatures']['chamber']}°C")
        print(f"WiFi Signal:   {summ['wifi_signal']}")
        print(
            f"AMS Temp/Hum:  {summ['ams_temp']}°C / Index {summ['ams_humidity']}/5 "
            f"({summ['ams_humidity_grade']}, RH: {summ['ams_humidity_rh_pct']})"
        )
        dry_str = f"ACTIVE ({summ['ams_dry_time_min']} min left)" if summ.get("ams_drying_active") else "Idle"
        tray_str = "Unloaded (255)" if summ.get("ams_tray_now") == "255" else f"Slot {int(summ['ams_tray_now']) + 1 if str(summ.get('ams_tray_now')).isdigit() else summ.get('ams_tray_now')}"
        print(f"AMS Drying:    {dry_str} | Extruder Tray: {tray_str}")
        print("\n--- AMS Filament Slots ---")
        for s in summ["ams_slots"]:
            k_tag = "cal" if s.get("k_calibrated") else "default-uncal"
            print(
                f"  Slot {s['slot']}: {s['material']} ({s.get('tray_info_idx') or '-'}) | "
                f"Color: {s['color_hex']} | Remaining: {s['remaining_pct']} | K: {s['k_factor']} ({k_tag})"
            )
        for w in summ.get("warnings", []):
            print(f"  [!] WARNING: {w}")
        print("===============================\n")

    elif args.command == "ams":
        summ = client.get_formatted_summary()
        print(json.dumps(summ["ams_slots"], indent=2, ensure_ascii=False))

    elif args.command == "json":
        summ = client.get_formatted_summary()
        print(json.dumps(summ, indent=2, ensure_ascii=False))

    elif args.command == "ls":
        files = client.list_sd_files(args.dir)
        print(json.dumps(files, indent=2, ensure_ascii=False))

    elif args.command == "upload":
        if not args.file:
            print("[!] Specify --file path", file=sys.stderr)
            sys.exit(1)
        client.upload_file_ftps(args.file)

    elif args.command == "camera":
        res = client.capture_camera_frame(args.out)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("success"):
            sys.exit(1)

    elif args.command == "light":
        ok = client.set_chamber_light(args.state)
        print(f"[+] Chamber light '{args.state}': {'OK' if ok else 'FAILED'}")
        if not ok:
            sys.exit(1)

    elif args.command == "control":
        if not args.action:
            print("[!] Specify --action pause|resume|stop", file=sys.stderr)
            sys.exit(1)
        ok = client.control_print(args.action)
        print(f"[+] Print control '{args.action}': {'OK' if ok else 'FAILED'}")
        if not ok:
            sys.exit(1)

    elif args.command == "start-print":
        if not args.file:
            print("[!] Specify --file <sd_filename.gcode.3mf>", file=sys.stderr)
            sys.exit(1)
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()]
        ok = client.start_print(
            args.file,
            confirmed_by_user=args.confirm_user_approved,
            ams_mapping=mapping,
        )
        print(f"[+] Start print '{args.file}': {'SENT' if ok else 'FAILED'}")
        if not ok:
            sys.exit(1)

    elif args.command == "dry":
        preset_cfg = DRYING_PRESETS.get(args.preset, {"temp": 65, "cooling_temp": 45, "hours": 6})
        temp_val = args.temp if args.temp is not None else preset_cfg["temp"]
        cool_val = args.cooling_temp if args.cooling_temp is not None else min(preset_cfg["cooling_temp"], temp_val)
        hours_val = args.hours if args.hours is not None else preset_cfg["hours"]
        res = client.start_drying(
            temp=temp_val,
            duration_hours=hours_val,
            cooling_temp=cool_val,
            rotate_tray=not args.no_rotate,
            ams_id=args.ams_id,
            confirmed_by_user=args.confirm_user_approved,
            skip_precheck=args.skip_precheck,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "dry-stop":
        res = client.stop_drying(
            ams_id=args.ams_id,
            confirmed_by_user=args.confirm_user_approved,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "skip":
        target_ids = []
        if args.ids:
            target_ids.extend(int(x.strip()) for x in args.ids.split(",") if x.strip())
        if args.names:
            if not args.file:
                print("[!] Specify --file <project.gcode.3mf> when using --names", file=sys.stderr)
                sys.exit(1)
            plate_info = inspect_3mf_plate(args.file, plate_index=args.plate)
            wanted = {n.strip().lower() for n in args.names.split(",") if n.strip()}
            for obj in plate_info.get("objects", []):
                if str(obj.get("name", "")).lower() in wanted and obj.get("identify_id") is not None:
                    target_ids.append(int(obj["identify_id"]))
        res = client.skip_objects(target_ids, confirmed_by_user=args.confirm_user_approved)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "preflight":
        if not args.file:
            print("[!] Specify --file <project.gcode.3mf>", file=sys.stderr)
            sys.exit(1)
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()] if args.ams_mapping else None
        res = client.preflight_check(args.file, ams_mapping=mapping, plate_index=args.plate)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("passed"):
            sys.exit(2)


if __name__ == "__main__":
    main()
