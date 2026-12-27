"""
Bambu Lab P1S / X2D MQTT, Implicit FTPS & Chamber Camera Client
---------------------------------------------------------------
Provides live telemetry, AMS filament tracking, humidity safety warnings,
Implicit FTPS (port 990) SD card listing/upload, chamber camera snapshots
(P1S port 6000 TLS / X2D RTSPS port 322), light/print controls, active chamber
preheat (X2D), and confirmation-gated remote print start.
Reads BAMBU_* (P1S) or BAMBU_X2D_* (X2D) credentials from .env or environment.
"""

import argparse
import datetime
import ftplib
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
import paho.mqtt.client as mqtt

try:
    import spool_ledger
except ImportError:
    spool_ledger = None

from printer_profiles import (
    get_ledger_path,
    get_printer_spec,
    normalize_printer_key,
    resolve_printer_credentials,
)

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

SPEED_LEVELS = {
    1: ("silent", "Silent (50%)"),
    2: ("standard", "Standard (100%)"),
    3: ("sport", "Sport (124%)"),
    4: ("ludicrous", "Ludicrous (166%)"),
}

SPEED_NAME_TO_LEVEL = {
    "1": 1, "silent": 1, "50": 1,
    "2": 2, "standard": 2, "normal": 2, "100": 2,
    "3": 3, "sport": 3, "124": 3,
    "4": 4, "ludicrous": 4, "166": 4,
}

STAGE_NAMES = {
    -1: "Idle",
    0: "Printing",
    1: "Auto Bed Leveling",
    2: "Heatbed Preheating",
    3: "Vibration Sweeping",
    4: "Changing Filament",
    5: "M400 Pause",
    6: "Paused (Filament Runout)",
    7: "Heating Hotend",
    8: "Calibrating Extrusion",
    9: "Scanning Bed Surface",
    10: "Inspecting First Layer",
    11: "Identifying Build Plate",
    13: "Homing Toolhead",
    14: "Cleaning Nozzle Tip",
    15: "Checking Extruder Temp",
    16: "Paused by User",
    17: "Front Cover Fell Off",
    19: "Calibrating Extrusion Flow",
    20: "Nozzle Temp Malfunction",
    21: "Heatbed Temp Malfunction",
    22: "Filament Unloading",
    24: "Filament Loading",
    25: "Motor Noise Calibration",
    255: "Idle",
}

HMS_KNOWN_PREFIXES = {
    "0300_0A00": "Hotend temperature abnormal / heater or thermistor fault",
    "0300_0D00": "Heatbed homing / Z-probe abnormal",
    "0300_1200": "Toolhead front cover fell off",
    "0300_4000": "Print task paused by user or M400",
    "0500_0500": "MicroSD card read/write error or missing",
    "0700_0100": "AMS slot failed to feed filament into extruder",
    "0700_0200": "AMS filament ran out or spool empty",
    "0700_2000": "AMS assist motor overloaded (tangled spool / PTFE friction)",
    "0700_4000": "AMS failed to pull back filament (check cutter / PTFE)",
    "0700_4500": "AMS filament broken inside hub or PTFE tube",
    "0700_5000": "AMS communication or motor fault",
    "07FF_2000": "AMS slot filament tangled / stuck",
    "0C00_0300": "Chamber / heatbed thermal warning",
}

HMS_SEVERITY = {1: "FATAL", 2: "SERIOUS", 3: "COMMON", 4: "INFO"}


def decode_hms_list(hms_raw: list) -> list[dict]:
    """Decodes Bambu MQTT hms [{attr, code}] entries into standard XXXX_XXXX_XXXX_XXXX codes."""
    decoded = []
    for item in hms_raw or []:
        if not isinstance(item, dict):
            continue
        try:
            attr = int(item.get("attr", 0))
            code = int(item.get("code", 0))
        except (ValueError, TypeError):
            continue
        p1 = (attr >> 16) & 0xFFFF
        p2 = attr & 0xFFFF
        p3 = (code >> 16) & 0xFFFF
        p4 = code & 0xFFFF
        full_code = f"{p1:04X}_{p2:04X}_{p3:04X}_{p4:04X}"
        prefix = f"{p1:04X}_{p2:04X}"
        sev_num = (code >> 16) & 0xF
        sev = HMS_SEVERITY.get(sev_num, "WARN")
        desc = HMS_KNOWN_PREFIXES.get(prefix, "See Bambu Lab HMS Wiki")
        decoded.append({
            "code": full_code,
            "severity": sev,
            "description": desc,
            "wiki_url": f"https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/{full_code}",
        })
    return decoded


def send_notification(title: str, message: str, enable_toast: bool = True, enable_telegram: bool = True) -> dict:
    """Sends optional Windows desktop toast and/or Telegram Bot notification (zero pip deps)."""
    res = {"toast": False, "telegram": False}
    if enable_telegram:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if bot_token and chat_id:
            try:
                url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
                body = urllib.parse.urlencode({
                    "chat_id": chat_id,
                    "text": f"🖨️ {title}\n{message}",
                }).encode("utf-8")
                req = urllib.request.Request(url, data=body, method="POST")
                with urllib.request.urlopen(req, timeout=8) as resp:
                    res["telegram"] = resp.status == 200
            except Exception:
                res["telegram"] = False

    if enable_toast and sys.platform == "win32":
        try:
            # Pass text strictly through environment variables (zero PowerShell string interpolation)
            clean_t = re.sub(r"[\x00-\x1f\x7f]", " ", str(title or "BambuP1S"))[:200]
            clean_m = re.sub(r"[\x00-\x1f\x7f]", " ", str(message or ""))[:500]
            env = os.environ.copy()
            env["P1S_TOAST_TITLE"] = clean_t
            env["P1S_TOAST_MSG"] = clean_m
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
                "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
                "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
                "$nodes = $tpl.GetElementsByTagName('text'); "
                "$nodes.Item(0).AppendChild($tpl.CreateTextNode($env:P1S_TOAST_TITLE)) > $null; "
                "$nodes.Item(1).AppendChild($tpl.CreateTextNode($env:P1S_TOAST_MSG)) > $null; "
                "$toast = [Windows.UI.Notifications.ToastNotification]::new($tpl); "
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('BambuP1S').Show($toast);"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                env=env,
                capture_output=True,
                timeout=6,
            )
            res["toast"] = r.returncode == 0
        except Exception:
            res["toast"] = False
    return res


def analyze_camera_frame_for_failure(
    curr_img_path: str,
    prev_img_path: str = None,
    onnx_model_path: str = None,
    threshold: float = 0.72,
) -> dict:
    """
    100% local offline print-failure & spaghetti detector for P1S chamber camera frames.
    Supports an optional user-supplied Obico/YOLO ONNX model via onnxruntime (SPAGHETTI_ONNX_MODEL)
    and defaults to a deterministic OpenCV multi-signal analyzer (chaotic strand entropy, isotropic
    edge dispersion, and optional checkpoint frame-delta spike on the central build-plate ROI).
    """
    import cv2
    import numpy as np

    curr_p = Path(curr_img_path)
    if not curr_p.exists():
        raise FileNotFoundError(f"Camera frame not found: {curr_p}")

    # Unicode-safe image read on Windows
    img = cv2.imdecode(np.fromfile(str(curr_p), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode camera frame: {curr_p}")

    h, w = img.shape[:2]
    y0, y1 = int(h * 0.18), int(h * 0.88)
    x0, x1 = int(w * 0.10), int(w * 0.90)
    roi = img[y0:y1, x0:x1]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

    # Optional ONNX spaghetti model path (strictly validates output tensor schema — never mixes bbox coords with scores)
    model_path = onnx_model_path or os.getenv("SPAGHETTI_ONNX_MODEL", "").strip()
    if model_path and Path(model_path).is_file():
        try:
            import onnxruntime as ort

            sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
            inp = sess.get_inputs()[0]
            shape = inp.shape
            ih = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) else 416
            iw = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) else 416
            resized = cv2.resize(roi, (iw, ih))
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            tensor = np.transpose(rgb, (2, 0, 1))[None, ...]
            outs = sess.run(None, {inp.name: tensor})
            arr = np.asarray(outs[0], dtype=np.float32)
            # Case A: binary/2-class classifier output: (1, 1), (1, 2), (1,), (2,)
            if arr.ndim <= 2 and arr.size in (1, 2):
                vec = arr.ravel()
                if vec.size == 1:
                    v = float(vec[0])
                    score = v if 0.0 <= v <= 1.0 else float(1.0 / (1.0 + np.exp(-np.clip(v, -20.0, 20.0))))
                else:
                    if np.all((vec >= 0.0) & (vec <= 1.0)) and abs(float(np.sum(vec)) - 1.0) <= 0.05:
                        score = float(vec[1])
                    else:
                        ex = np.exp(np.clip(vec - float(np.max(vec)), -20.0, 20.0))
                        score = float(ex[1] / np.sum(ex))
            # Case B: YOLO-style detector output: (1, N, 5+C) or (1, 4+C, N) — inspect ONLY confidence columns, NEVER xywh!
            elif arr.ndim == 3 and arr.shape[0] == 1:
                a2 = arr[0]
                if a2.shape[1] >= 5 and a2.shape[0] >= a2.shape[1]:
                    # (N, 4 + obj + classes)
                    conf_mat = a2[:, 4:]
                    if conf_mat.shape[1] >= 2:
                        scores_arr = conf_mat[:, 0] * np.max(conf_mat[:, 1:], axis=1)
                    else:
                        scores_arr = conf_mat[:, 0]
                elif a2.shape[0] >= 5 and a2.shape[1] > a2.shape[0]:
                    # YOLOv8 transposed (4 + classes, N)
                    conf_mat = a2[4:, :]
                    scores_arr = np.max(conf_mat, axis=0)
                else:
                    raise ValueError(f"Unrecognized 3D ONNX detector output shape: {arr.shape}")
                raw_max = float(np.max(scores_arr)) if scores_arr.size else 0.0
                if raw_max < -20.0 or raw_max > 20.0:
                    raise ValueError(f"ONNX confidence column out of range ({raw_max:.2f}); refusing bbox-coord misparse")
                score = raw_max if 0.0 <= raw_max <= 1.0 else float(1.0 / (1.0 + np.exp(-raw_max)))
            else:
                raise ValueError(f"Unsupported ONNX output tensor shape {arr.shape}; falling back to OpenCV")
            score = round(max(0.0, min(1.0, score)), 4)
            return {
                "backend": "onnx",
                "model": Path(model_path).name,
                "anomaly_score": score,
                "threshold": float(threshold),
                "suspected_failure": score >= float(threshold),
                "signals": {"onnx_confidence": score},
            }
        except Exception as exc:
            onnx_err = str(exc)
    else:
        onnx_err = None

    # OpenCV multi-signal chaotic-strand & detachment heuristics
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blur, 55, 145)
    edge_density = float(np.mean(edges > 0))

    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    strong = mag > 25.0
    if int(np.sum(strong)) > 64:
        angles = np.mod(np.arctan2(gy[strong], gx[strong]), np.pi)
        hist, _ = np.histogram(angles, bins=12, range=(0.0, np.pi))
        probs = hist.astype(np.float64) / max(1.0, float(np.sum(hist)))
        nz_p = probs[probs > 0]
        # Normalized Shannon entropy in [0, 1]: structured layers ~0.55-0.78, chaotic spaghetti ~0.92-1.0
        orient_entropy = float(-np.sum(nz_p * np.log(nz_p)) / np.log(12.0))
    else:
        orient_entropy = 0.0

    # High-frequency fine-strand score (requires both dense fine edges AND isotropic chaos)
    density_term = min(1.0, max(0.0, (edge_density - 0.06) / 0.16))
    entropy_term = min(1.0, max(0.0, (orient_entropy - 0.78) / 0.20))
    frame_delta = 0.0
    if prev_img_path and Path(prev_img_path).exists():
        prev = cv2.imdecode(np.fromfile(str(prev_img_path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if prev is not None and prev.shape == img.shape:
            prev_gray = cv2.cvtColor(prev[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
            diff = cv2.absdiff(blur, cv2.GaussianBlur(prev_gray, (3, 3), 0))
            changed_ratio = float(np.mean(diff > 28))
            frame_delta = min(1.0, max(0.0, (changed_ratio - 0.08) / 0.25))

    # Combined anomaly score: chaotic strands dominate; sudden frame-delta boosts confidence
    score = (0.55 * density_term * (0.4 + 0.6 * entropy_term)) + (0.25 * entropy_term * min(1.0, edge_density / 0.08)) + (0.20 * frame_delta)
    score = round(max(0.0, min(1.0, float(score))), 4)
    signals = {
        "edge_density": round(edge_density, 4),
        "orientation_entropy": round(orient_entropy, 4),
        "frame_delta": round(frame_delta, 4),
    }
    if onnx_err:
        signals["onnx_fallback_reason"] = onnx_err

    return {
        "backend": "opencv",
        "anomaly_score": score,
        "threshold": float(threshold),
        "suspected_failure": score >= float(threshold),
        "signals": signals,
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
        project_nozzle_mm = None
        printer_settings_id = None
        if "Metadata/project_settings.config" in names:
            try:
                pcfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8", errors="replace"))
                raw_nd = pcfg.get("nozzle_diameter")
                if isinstance(raw_nd, list) and raw_nd:
                    raw_nd = raw_nd[0]
                if raw_nd not in (None, ""):
                    project_nozzle_mm = round(float(raw_nd), 2)
                printer_settings_id = pcfg.get("printer_settings_id")
            except Exception:
                pass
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
                    if len(plates) == 1 and int(plate_index) == 1:
                        target_plate = plates[0]
                    else:
                        avail = [
                            next((md.attrib.get("value") for md in pl.findall("metadata") if md.attrib.get("key") == "index"), "?")
                            for pl in plates
                        ]
                        raise ValueError(
                            f"Plate index {plate_index} not found in {src.name} (available plates: {avail})."
                        )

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
                    "nozzle_diameter_mm": project_nozzle_mm,
                    "printer_settings_id": printer_settings_id,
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
            "nozzle_diameter_mm": project_nozzle_mm,
            "printer_settings_id": printer_settings_id,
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

    def storbinary(self, cmd, fp, blocksize=8192, callback=None, rest=None):
        """Bambu P1S embedded FTPS skips reciprocal TLS close_notify on STOR data sockets; avoid hanging on unwrap()."""
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while True:
                buf = fp.read(blocksize)
                if not buf:
                    break
                conn.sendall(buf)
                if callback:
                    callback(buf)
            if isinstance(conn, ssl.SSLSocket):
                try:
                    conn.settimeout(1.5)
                    conn.unwrap()
                except Exception:
                    pass
        return self.voidresp()


def _deep_merge(dst: dict, src: dict) -> dict:
    """Recursively merges MQTT delta dicts so partial updates never wipe nested ams/vt_tray trees."""
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def _safe_int(val, default: int = -1) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return default


def _is_mqtt_error(err_code) -> bool:
    if err_code is None:
        return False
    if isinstance(err_code, (int, float)):
        return int(err_code) != 0
    s = str(err_code).strip()
    return bool(s and s != "0")


def _sanitize_sd_path(remote_path: str, require_printable: bool = False) -> str:
    """Validates and normalizes a remote SD card path, blocking traversal, CRLF, and system folders."""
    raw = str(remote_path or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"Invalid remote SD path: {remote_path!r}")
    norm = raw.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Path traversal forbidden in remote SD path: {remote_path!r}")
    clean = "/" + "/".join(parts)
    if require_printable:
        lower = clean.lower()
        protected_roots = ("/recorder/", "/logger/", "/ipcam/", "/timelapse/", "/cache/", "/model/")
        if any(lower.startswith(pr) for pr in protected_roots) or lower in (
            "/recorder", "/logger", "/ipcam", "/timelapse", "/cache", "/model"
        ):
            raise PermissionError(f"Refusing destructive operation inside protected SD folder: {clean}")
        if not lower.endswith((".3mf", ".gcode")):
            raise PermissionError(f"Refusing deletion of non-printable file '{clean}' (only .3mf/.gcode allowed).")
    return clean


def _parse_ftp_list_mtime(month_s: str, day_s: str, year_or_time: str) -> float | None:
    """Parses POSIX FTP LIST timestamp ('Dec 26 14:30' or 'Dec 26 2025') to Unix epoch."""
    now = datetime.datetime.now()
    try:
        if ":" in year_or_time:
            dt = datetime.datetime.strptime(f"{now.year} {month_s} {day_s} {year_or_time}", "%Y %b %d %H:%M")
            if dt > now + datetime.timedelta(days=2):
                dt = dt.replace(year=now.year - 1)
        else:
            dt = datetime.datetime.strptime(f"{year_or_time} {month_s} {day_s}", "%Y %b %d")
        return dt.timestamp()
    except ValueError:
        return None


def _material_family_match(req_type: str, loaded_mat: str, loaded_type: str) -> bool:
    """Strictly compares required vs loaded filament families (distinguishing SUPPORT interfaces from base plastics)."""
    req = str(req_type or "").upper().strip()
    if not req or req == "UNKNOWN":
        return True
    l_all = f"{loaded_type} {loaded_mat}".upper()
    if "SUPPORT" in req:
        return "SUPPORT" in l_all
    if "SUPPORT" in l_all:
        return False
    for fam in ("PETG", "PLA", "TPU", "ABS", "ASA", "PA", "PC"):
        if fam in req:
            return fam in l_all
    req_base = req.split("-")[0].split()[0]
    return bool(req_base and req_base in l_all)


class BambuP1SClient:
    def __init__(self, ip=None, serial=None, access_code=None, printer=None):
        self.printer_key = normalize_printer_key(printer)
        self.printer_spec = get_printer_spec(self.printer_key)
        self.ledger_path = get_ledger_path(self.printer_key)
        env_ip, env_serial, env_code = resolve_printer_credentials(self.printer_key)
        if self.printer_key == "p1s":
            self.ip = ip or env_ip or DEFAULT_IP
            self.serial = serial or env_serial or DEFAULT_SERIAL
            self.access_code = access_code or env_code or DEFAULT_ACCESS_CODE
        else:
            self.ip = ip or env_ip
            self.serial = serial or env_serial
            self.access_code = access_code or env_code
        self.last_report = {}
        self.connected = False
        self._seq = 0
        self._last_cmd_ack = None

        if not self.ip or not self.serial or not self.access_code:
            prefix = self.printer_spec["env_prefix"]
            raise ValueError(
                f"Missing {self.printer_spec['display_name']} credentials "
                f"({prefix}_IP, {prefix}_SERIAL, {prefix}_ACCESS_CODE). "
                "Configure them in d:\\AI\\3d\\.env (see .env.example)."
            )

    def _next_seq(self) -> str:
        self._seq = (self._seq + 1) % 100000
        return str(self._seq)

    def _create_mqtt_client(self):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"p1s_client_{uuid.uuid4().hex[:12]}",
        )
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
        """Fetch latest telemetry snapshot from printer using recursive deep-merge."""
        client = self._create_mqtt_client()
        result: dict = {}
        self.connected = False

        def on_connect(c, userdata, flags, rc, properties=None):
            if rc == 0:
                self.connected = True
                c.subscribe(f"device/{self.serial}/report")
                req_push = {"pushing": {"sequence_id": self._next_seq(), "command": "pushall"}}
                req_ver = {"info": {"sequence_id": self._next_seq(), "command": "get_version"}}
                c.publish(f"device/{self.serial}/request", json.dumps(req_push))
                c.publish(f"device/{self.serial}/request", json.dumps(req_ver))

        def on_message(c, userdata, msg):
            try:
                payload = json.loads(msg.payload.decode("utf-8"))
                if "print" in payload and isinstance(payload["print"], dict):
                    _deep_merge(result, payload["print"])
                if "info" in payload and isinstance(payload["info"], dict) and payload["info"].get("command") == "get_version":
                    result["_version_info"] = payload["info"]
            except Exception as e:
                print(f"[!] MQTT decode error: {e}", file=sys.stderr)

        client.on_connect = on_connect
        client.on_message = on_message

        try:
            client.connect(self.ip, MQTT_PORT, 10)
            client.loop_start()
            start = time.time()
            while time.time() - start < timeout:
                has_core = ("gcode_state" in result) and (
                    "ams" in result or "nozzle_temper" in result or "bed_temper" in result
                )
                if has_core and ("_version_info" in result or (time.time() - start) >= 1.8):
                    break
                time.sleep(0.12)
        except Exception as exc:
            print(f"[!] MQTT connection failed ({self.ip}:{MQTT_PORT}): {exc}", file=sys.stderr)
        finally:
            try:
                client.disconnect()
            except Exception:
                pass
            client.loop_stop()

        self.last_report = result
        return result

    def get_formatted_summary(self, status=None):
        """Return structured status dictionary (with backwards-compatible keys + multi-AMS & vt_tray)."""
        if status is None:
            status = self.get_status()

        reachable = bool(status)
        if not reachable:
            return {
                "printer": self.printer_spec["display_name"],
                "printer_key": self.printer_key,
                "reachable": False,
                "firmware_version": "Unknown",
                "ams_firmware": [],
                "firmware_modules": {},
                "state": "OFFLINE",
                "stage_code": 255,
                "stage_name": "Offline / Unreachable",
                "current_task": "None",
                "progress_percent": 0,
                "remaining_time_minutes": 0,
                "layer_num": 0,
                "total_layer_num": 0,
                "speed_level": 2,
                "speed_label": "Unknown",
                "speed_magnitude": 100,
                "nozzle_diameter_mm": None,
                "nozzles_mm": [],
                "nozzle_type": "unknown",
                "temperatures": {
                    "nozzle_actual": None,
                    "nozzle_target": None,
                    "bed_actual": None,
                    "bed_target": None,
                    "chamber": None,
                    "chamber_target": None,
                },
                "bed_safe_to_remove": False,
                "fans": {"part_cooling": "0", "heatbreak": "0", "auxiliary": "0", "exhaust": "0"},
                "hms_alerts": [],
                "print_error": 0,
                "ams_humidity": "Unknown",
                "ams_humidity_grade": "Unknown",
                "ams_humidity_rh_pct": "N/A",
                "ams_temp": "Unknown",
                "ams_dry_time_min": 0,
                "ams_drying_active": False,
                "ams_tray_now": "255",
                "ams_unit_id": 0,
                "ams_slots": [],
                "ams_spools": [],
                "external_spool": None,
                "warnings": [
                    "Printer MQTT unreachable — telemetry unavailable. "
                    "Do NOT assume the printer is idle or the bed is cool."
                ],
                "wifi_signal": "N/A",
            }

        ams_data = status.get("ams", {}) or {}
        ams_list = ams_data.get("ams", []) or []
        trays = []
        humidity_idx = ams_list[0].get("humidity", "Unknown") if ams_list else "No AMS"
        humidity_rh_raw = ams_list[0].get("humidity_raw") if ams_list else None
        ams_dry_time_min = max((_safe_int(u.get("dry_time"), 0) for u in ams_list), default=0)
        ams_unit_id = _safe_int(ams_list[0].get("id"), 0) if ams_list else 0
        tray_now = str(ams_data.get("tray_now", "255"))
        humidity_grade = "Unknown"

        try:
            humidity_grade = AMS_HUMIDITY_GRADES.get(int(humidity_idx), f"Index {humidity_idx}")
        except (ValueError, TypeError):
            pass

        for u_pos, unit in enumerate(ams_list):
            u_id = _safe_int(unit.get("id"), u_pos)
            u_hum = unit.get("humidity", humidity_idx)
            for t in unit.get("tray", []) or []:
                t_id_i = _safe_int(t.get("id"), -1)
                tray_type = t.get("tray_type", "") or ""
                sub_brand = t.get("tray_sub_brands", "") or ""
                tray_info_idx = t.get("tray_info_idx", "") or ""
                color = t.get("tray_color", "") or ""
                k_val = t.get("k", 0.0)
                cali_idx = _safe_int(t.get("cali_idx"), -1)
                remain = _safe_int(t.get("remain"), -1)
                tray_weight_g = float(_safe_int(t.get("tray_weight"), 1000) or 1000)
                t_min = _safe_int(t.get("nozzle_temp_min"), 0)
                t_max = _safe_int(t.get("nozzle_temp_max"), 0)

                slot_1based = (u_id * 4 + t_id_i + 1) if t_id_i >= 0 else "?"
                ledger_entry = (
                    spool_ledger.get_slot(slot_1based, path=self.ledger_path)
                    if (spool_ledger and isinstance(slot_1based, int) and 1 <= slot_1based <= 4)
                    else None
                )
                trays.append({
                    "slot": slot_1based,
                    "ams_unit": u_id,
                    "ams_humidity": u_hum,
                    "material": f"{tray_type} {sub_brand}".strip() if tray_type else "Empty",
                    "tray_type": tray_type or "Empty",
                    "tray_info_idx": tray_info_idx,
                    "color_hex": f"#{color[:6]}" if color else "#FFFFFF",
                    "tray_weight_g": tray_weight_g,
                    "remaining_pct": f"{remain}%" if remain >= 0 else "Unknown / RFID absent",
                    "k_factor": round(float(k_val), 4) if k_val else 0.0,
                    "cali_idx": cali_idx,
                    "k_calibrated": cali_idx >= 0,
                    "temp_range": f"{t_min}-{t_max}°C" if t_min else "N/A",
                    "ledger_profile": ledger_entry.get("profile") if ledger_entry else None,
                    "ledger_status": ledger_entry.get("status", "loaded") if ledger_entry else None,
                    "ledger_remaining_g": ledger_entry.get("remaining_g") if ledger_entry else None,
                    "ledger_dried_at": ledger_entry.get("dried_at") if ledger_entry else None,
                })

        # External rear spool holder (vt_tray / tray index 254)
        external_spool = None
        vt = status.get("vt_tray")
        if isinstance(vt, dict):
            vt_type = vt.get("tray_type", "") or ""
            vt_sub = vt.get("tray_sub_brands", "") or ""
            vt_col = vt.get("tray_color", "") or ""
            vt_rem = _safe_int(vt.get("remain"), -1)
            vt_wt = float(_safe_int(vt.get("tray_weight"), 1000) or 1000)
            ext_ledger = spool_ledger.get_slot("external", path=self.ledger_path) if spool_ledger else None
            external_spool = {
                "slot": "external",
                "material": f"{vt_type} {vt_sub}".strip() if vt_type else (ext_ledger.get("material", "Empty") if ext_ledger else "Empty"),
                "tray_type": vt_type or (ext_ledger.get("material", "Empty") if ext_ledger else "Empty"),
                "tray_info_idx": vt.get("tray_info_idx", "") or "",
                "color_hex": f"#{vt_col[:6]}" if vt_col else (ext_ledger.get("color_hex", "#FFFFFF") if ext_ledger else "#FFFFFF"),
                "tray_weight_g": vt_wt,
                "remaining_pct": f"{vt_rem}%" if vt_rem >= 0 else "Unknown / RFID absent",
                "k_factor": round(float(vt.get("k", 0.0) or 0.0), 4),
                "cali_idx": _safe_int(vt.get("cali_idx"), -1),
                "k_calibrated": _safe_int(vt.get("cali_idx"), -1) >= 0,
                "ledger_profile": ext_ledger.get("profile") if ext_ledger else None,
                "ledger_status": ext_ledger.get("status", "loaded") if ext_ledger else None,
                "ledger_remaining_g": ext_ledger.get("remaining_g") if ext_ledger else None,
                "ledger_dried_at": ext_ledger.get("dried_at") if ext_ledger else None,
            }

        hms_alerts = decode_hms_list(status.get("hms", []))
        warnings = []
        try:
            hum_int = int(humidity_idx)
            if 1 <= hum_int <= 2 and any("PETG" in s["material"].upper() for s in trays):
                warnings.append(
                    f"AMS humidity index is {hum_int}/5 ({humidity_grade}) with PETG loaded — "
                    "dry spool at 65°C for 6-8h or recharge desiccant before printing."
                )
        except (ValueError, TypeError):
            pass
        for ha in hms_alerts:
            warnings.append(f"HMS [{ha['severity']}] {ha['code']}: {ha['description']}")

        raw_nozzle_d = status.get("nozzle_diameter")
        nozzles_mm: list[float] = []
        if isinstance(raw_nozzle_d, list):
            for nd in raw_nozzle_d:
                try:
                    if nd not in (None, ""):
                        nozzles_mm.append(round(float(nd), 2))
                except (ValueError, TypeError):
                    pass
        elif raw_nozzle_d not in (None, ""):
            try:
                nozzles_mm.append(round(float(raw_nozzle_d), 2))
            except (ValueError, TypeError):
                pass
        if not nozzles_mm:
            dev_nozzles = (status.get("device") or {}).get("nozzle", {}).get("info", [])
            if isinstance(dev_nozzles, list):
                for ni in dev_nozzles:
                    if isinstance(ni, dict) and ni.get("diameter") not in (None, ""):
                        try:
                            nozzles_mm.append(round(float(ni["diameter"]), 2))
                        except (ValueError, TypeError):
                            pass
        nozzle_d_mm = nozzles_mm[0] if nozzles_mm else None

        chamber_target_val = status.get("chamber_target_temper")
        if chamber_target_val is None:
            ctc_info = (status.get("device") or {}).get("ctc", {}).get("info", {})
            if isinstance(ctc_info, dict):
                chamber_target_val = ctc_info.get("temp", 0)
            else:
                chamber_target_val = 0

        spd_lvl = status.get("spd_lvl")
        try:
            spd_lvl_i = int(spd_lvl) if spd_lvl is not None else 2
        except (ValueError, TypeError):
            spd_lvl_i = 2
        _, spd_label = SPEED_LEVELS.get(spd_lvl_i, ("standard", f"Level {spd_lvl_i}"))

        stg_cur = status.get("stg_cur", 255)
        try:
            stg_cur_i = int(stg_cur)
        except (ValueError, TypeError):
            stg_cur_i = 255

        bed_actual_val = status.get("bed_temper", 0)
        try:
            bed_safe = float(bed_actual_val) < 40.0
        except (ValueError, TypeError):
            bed_safe = False

        version_info = status.get("_version_info", {}) if isinstance(status, dict) else {}
        modules = version_info.get("module", []) if isinstance(version_info, dict) else []
        firmware_modules = {
            m.get("name"): m.get("sw_ver")
            for m in modules
            if isinstance(m, dict) and m.get("name") and m.get("sw_ver")
        }
        printer_fw = firmware_modules.get("ota")
        ams_fw_list = [
            f"{m.get('product_name') or m.get('name')}: {m.get('sw_ver')}"
            for m in modules
            if isinstance(m, dict)
            and str(m.get("name", "")).startswith(("ams", "n3f"))
            and m.get("sw_ver")
        ]

        summary = {
            "printer": self.printer_spec["display_name"],
            "printer_key": self.printer_key,
            "reachable": True,
            "firmware_version": printer_fw or "Unknown",
            "ams_firmware": ams_fw_list,
            "firmware_modules": firmware_modules,
            "state": status.get("gcode_state", "IDLE"),
            "stage_code": stg_cur_i,
            "stage_name": STAGE_NAMES.get(stg_cur_i, f"Stage {stg_cur_i}"),
            "current_task": status.get("subtask_name", "None"),
            "progress_percent": status.get("mc_percent", 0),
            "remaining_time_minutes": status.get("mc_remaining_time", 0),
            "layer_num": int(status.get("layer_num", 0) or 0),
            "total_layer_num": int(status.get("total_layer_num", 0) or 0),
            "speed_level": spd_lvl_i,
            "speed_label": spd_label,
            "speed_magnitude": int(status.get("spd_mag", 100) or 100),
            "nozzle_diameter_mm": nozzle_d_mm,
            "nozzles_mm": nozzles_mm,
            "nozzle_type": status.get("nozzle_type", "unknown"),
            "temperatures": {
                "nozzle_actual": status.get("nozzle_temper", 0),
                "nozzle_target": status.get("nozzle_target_temper", 0),
                "bed_actual": bed_actual_val,
                "bed_target": status.get("bed_target_temper", 0),
                "chamber": status.get("chamber_temper", 0),
                "chamber_target": chamber_target_val,
            },
            "bed_safe_to_remove": bed_safe,
            "fans": {
                "part_cooling": status.get("cooling_fan_speed", "0"),
                "heatbreak": status.get("heatbreak_fan_speed", "0"),
                "auxiliary": status.get("big_fan1_speed", "0"),
                "exhaust": status.get("big_fan2_speed", "0"),
            },
            "hms_alerts": hms_alerts,
            "print_error": status.get("print_error", 0),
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
            "external_spool": external_spool,
            "warnings": warnings,
            "wifi_signal": status.get("wifi_signal", "N/A"),
        }
        return summary

    def list_sd_files(self, directory: str = "/") -> list[dict]:
        """Lists files on the printer's MicroSD card via Implicit FTPS (port 990) with parsed mtimes."""
        clean_dir = _sanitize_sd_path(directory)
        ftps = self._get_ftps()
        results = []
        try:
            ftps.cwd(clean_dir)
            lines = []
            ftps.retrlines("LIST", lines.append)
            for line in lines:
                parts = line.split(maxsplit=8)
                if len(parts) >= 9:
                    mtime_ts = _parse_ftp_list_mtime(parts[5], parts[6], parts[7])
                    results.append({
                        "name": parts[8],
                        "is_dir": line.startswith("d"),
                        "size_bytes": int(parts[4]) if parts[4].isdigit() else 0,
                        "mtime_raw": f"{parts[5]} {parts[6]} {parts[7]}",
                        "mtime_ts": mtime_ts,
                    })
                else:
                    results.append({"raw": line})
            return results
        finally:
            try:
                ftps.quit()
            except Exception:
                pass

    def upload_file_ftps(self, local_path, remote_filename=None, confirmed_by_user: bool = False):
        """Uploads a .gcode.3mf or .3mf file to P1S SD Card via Implicit FTPS (port 990, confirmation-gated)."""
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: SD upload blocked unless confirmed_by_user=True."
            )
        if not os.path.exists(local_path):
            raise FileNotFoundError(f"Local file not found: {local_path}")

        if remote_filename is None:
            remote_filename = os.path.basename(local_path)
        remote_filename = _sanitize_sd_path(remote_filename)

        local_size = os.path.getsize(local_path)
        print(f"[*] Uploading {local_path} ({local_size:,} bytes) to P1S Implicit FTPS as {remote_filename}...")
        ftps = self._get_ftps()
        try:
            with open(local_path, "rb") as f:
                ftps.storbinary(f"STOR {remote_filename}", f, blocksize=65536)
            try:
                remote_size = ftps.size(remote_filename)
            except Exception:
                remote_size = None
        finally:
            try:
                ftps.quit()
            except Exception:
                pass

        if remote_size is not None and int(remote_size) != local_size:
            raise IOError(f"FTPS size mismatch for {remote_filename}: local={local_size} vs remote={remote_size}")
        verify_note = "size verified" if remote_size is not None else "size unverified (FTPS SIZE unsupported)"
        print(f"[+] Successfully uploaded {remote_filename} ({local_size:,} bytes, {verify_note}) to Bambu P1S SD card!")
        return True

    def delete_sd_file(self, remote_filename: str, confirmed_by_user: bool = False) -> dict:
        """Deletes a single printable .3mf/.gcode file from P1S SD card via Implicit FTPS (confirmation-gated)."""
        if not confirmed_by_user:
            raise PermissionError("SAFETY GATE: SD deletion blocked unless confirmed_by_user=True.")
        clean_path = _sanitize_sd_path(remote_filename, require_printable=True)
        ftps = self._get_ftps()
        try:
            ftps.delete(clean_path)
            return {"deleted": True, "path": clean_path}
        finally:
            try:
                ftps.quit()
            except Exception:
                pass

    def cleanup_sd(
        self,
        directory: str = "/",
        keep_latest: int = 10,
        dry_run: bool = True,
        confirmed_by_user: bool = False,
    ) -> dict:
        """Lists or removes oldest .3mf/.gcode files from SD root (sorted oldest-first by FTP mtime)."""
        clean_dir = _sanitize_sd_path(directory)
        entries = self.list_sd_files(clean_dir)
        printable = [
            e for e in entries
            if not e.get("is_dir")
            and str(e.get("name", "")).lower().endswith((".3mf", ".gcode"))
        ]
        unparsed = [e["name"] for e in printable if e.get("mtime_ts") is None]
        if unparsed and not dry_run:
            raise RuntimeError(
                f"SAFETY GATE: Refusing SD cleanup because FTP timestamps could not be parsed for {len(unparsed)} "
                f"file(s) (e.g. {unparsed[:3]}). Delete specific files manually via sd-rm."
            )
        printable.sort(key=lambda e: (e.get("mtime_ts") if e.get("mtime_ts") is not None else -1.0, e.get("name", "")))
        to_remove = (
            printable[:-keep_latest]
            if keep_latest > 0 and len(printable) > keep_latest
            else ([] if keep_latest > 0 else printable)
        )
        if dry_run:
            return {
                "dry_run": True,
                "directory": clean_dir,
                "total_printable": len(printable),
                "keep_latest": keep_latest,
                "unparsed_timestamps": unparsed,
                "candidates": [e["name"] for e in to_remove],
            }
        if not confirmed_by_user:
            raise PermissionError("SAFETY GATE: SD cleanup deletion blocked unless confirmed_by_user=True.")
        deleted = []
        failed = []
        ftps = self._get_ftps()
        try:
            base = clean_dir.rstrip("/")
            for e in to_remove:
                rpath = _sanitize_sd_path(f"{base}/{e['name']}" if base else f"/{e['name']}", require_printable=True)
                try:
                    ftps.delete(rpath)
                    deleted.append(rpath)
                except Exception as exc:
                    failed.append({"path": rpath, "error": str(exc)})
        finally:
            try:
                ftps.quit()
            except Exception:
                pass
        return {"dry_run": False, "deleted": deleted, "failed": failed}

    def _capture_p1s_tls_frame(self, timeout: float = 5.0) -> bytes | None:
        """Captures a single JPEG frame from the P1S proprietary TLS stream on port 6000."""
        import struct

        auth_pkt = (
            struct.pack("<IIII", 0x40, 0x3000, 0, 0)
            + b"bblp".ljust(32, b"\x00")
            + self.access_code.encode("ascii").ljust(32, b"\x00")
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        try:
            with socket.create_connection((self.ip, 6000), timeout=timeout) as raw_sock:
                with ctx.wrap_socket(raw_sock, server_hostname=self.ip) as ssock:
                    deadline = time.time() + timeout
                    ssock.settimeout(max(0.2, deadline - time.time()))
                    ssock.sendall(auth_pkt)
                    buf = b""
                    while time.time() < deadline:
                        rem = deadline - time.time()
                        if rem <= 0.0:
                            break
                        ssock.settimeout(max(0.2, rem))
                        chunk = ssock.recv(8192)
                        if not chunk:
                            break
                        buf += chunk
                        while len(buf) >= 16:
                            payload_size = struct.unpack("<I", buf[:4])[0]
                            if payload_size == 0:
                                # Skip 16-byte heartbeat / empty frame header
                                buf = buf[16:]
                                continue
                            if payload_size > 5_000_000:
                                return None
                            total_len = 16 + payload_size
                            if len(buf) < total_len:
                                break
                            frame_bytes = buf[16:total_len]
                            buf = buf[total_len:]
                            if frame_bytes.startswith(b"\xff\xd8"):
                                eoi = frame_bytes.rfind(b"\xff\xd9")
                                if eoi >= 2:
                                    return frame_bytes[: eoi + 2]
        except Exception:
            return None
        return None

    def _capture_rtsps_frame(self, output_path: str, timeout: float = 8.0) -> dict:
        """Captures a single JPEG frame from an X2D/X1C RTSPS chamber camera stream (never leaks credentials)."""
        safe_url = f"rtsps://bblp:***@{self.ip}:{CAMERA_PORT}/streaming/live/1"
        real_url = f"rtsps://bblp:{self.access_code}@{self.ip}:{CAMERA_PORT}/streaming/live/1"
        try:
            import cv2

            prev_opts = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
            cap = cv2.VideoCapture(real_url, cv2.CAP_FFMPEG)
            try:
                if cap.isOpened():
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        ok_enc, buf = cv2.imencode(".jpg", frame)
                        if ok_enc:
                            Path(output_path).write_bytes(buf.tobytes())
                            h, w = frame.shape[:2]
                            return {
                                "success": True,
                                "saved_to": output_path,
                                "width": w,
                                "height": h,
                                "transport": "rtsps",
                            }
            finally:
                cap.release()
                if prev_opts is None:
                    os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
                else:
                    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = prev_opts
        except Exception:
            pass

        try:
            r = subprocess.run(
                [
                    "ffmpeg", "-y", "-rtsp_transport", "tcp",
                    "-i", real_url, "-frames:v", "1", "-q:v", "2", output_path,
                ],
                capture_output=True,
                timeout=timeout,
            )
            if r.returncode == 0 and Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                return {"success": True, "saved_to": output_path, "width": None, "height": None, "transport": "rtsps_ffmpeg"}
        except Exception:
            pass

        return {
            "success": False,
            "transport": "rtsps",
            "error": (
                f"Failed to capture JPEG frame from {self.printer_spec['display_name']} RTSPS stream "
                f"({safe_url}). Verify printer power, LAN Mode, and camera availability."
            ),
        }

    def capture_camera_frame(self, output_path: str = None) -> dict:
        """Captures a live JPEG frame from P1S TLS (port 6000) or X2D RTSPS (port 322) camera stream."""
        if not output_path:
            out_dir = Path(__file__).resolve().parent.parent / "work" / "cam_checks"
            out_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(out_dir / f"{self.printer_key}_camera_{time.strftime('%Y%m%d_%H%M%S')}.jpg")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        if self.printer_spec.get("camera_transport") == "rtsps":
            return self._capture_rtsps_frame(output_path, timeout=8.0)

        jpeg_bytes = self._capture_p1s_tls_frame(timeout=6.0)
        if jpeg_bytes:
            Path(output_path).write_bytes(jpeg_bytes)
            w, h = None, None
            try:
                import cv2
                import numpy as np

                img = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    h, w = img.shape[:2]
            except Exception:
                pass
            return {"success": True, "saved_to": output_path, "width": w, "height": h, "transport": "tls_6000"}

        return {
            "success": False,
            "error": f"Failed to capture JPEG frame from {self.printer_spec['display_name']} TLS camera stream on {self.ip}:6000. Verify printer power, LAN Mode, and camera connection.",
        }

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
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        if _is_mqtt_error(err_code):
            print(f"[!] {self._format_mqtt_err(err_code)}", file=sys.stderr)
            return False
        return sent

    def control_print(self, action: str, confirmed_by_user: bool = False) -> bool:
        """Pauses, resumes, or stops the active print ('pause' | 'resume' | 'stop').
        SAFETY GATE: 'stop' and 'resume' strictly require confirmed_by_user=True."""
        act = action.lower().strip()
        if act not in ("pause", "resume", "stop"):
            raise ValueError("action must be 'pause', 'resume', or 'stop'")
        if act in ("stop", "resume") and not confirmed_by_user:
            raise PermissionError(
                f"SAFETY GATE: control_print('{act}') blocked unless confirmed_by_user=True."
            )
        payload = {"print": {"sequence_id": self._next_seq(), "command": act}}
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        if _is_mqtt_error(err_code):
            print(f"[!] {self._format_mqtt_err(err_code)}", file=sys.stderr)
            return False
        return sent

    def set_speed(self, level_or_name, confirmed_by_user: bool = False) -> dict:
        """Sets P1S print speed mode: silent(1), standard(2), sport(3), ludicrous(4) (confirmation-gated)."""
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: set_speed blocked unless confirmed_by_user=True."
            )
        key = str(level_or_name).strip().lower()
        if key not in SPEED_NAME_TO_LEVEL:
            raise ValueError("Invalid speed mode. Expected silent|standard|sport|ludicrous or 1..4.")
        lvl = SPEED_NAME_TO_LEVEL[key]
        payload = {"print": {"sequence_id": self._next_seq(), "command": "print_speed", "param": str(lvl)}}
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        has_err = _is_mqtt_error(err_code)
        return {
            "sent": sent and not has_err,
            "level": lvl,
            "label": SPEED_LEVELS[lvl][1],
            "err_code": err_code if has_err else None,
            "error": self._format_mqtt_err(err_code) if has_err else None,
        }

    def unload_filament(self, confirmed_by_user: bool = False, wait_timeout_s: float = 0.0) -> dict:
        """Unloads active filament back into AMS over local MQTT (confirmation-gated)."""
        if not confirmed_by_user:
            raise PermissionError("SAFETY GATE: unload_filament blocked unless confirmed_by_user=True.")
        payload = {"print": {"sequence_id": self._next_seq(), "command": "unload_filament"}}
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        unloaded = False
        if sent and not err_code and wait_timeout_s > 0:
            deadline = time.time() + wait_timeout_s
            while time.time() < deadline:
                time.sleep(3.0)
                st = self.get_status(timeout=4.0)
                if str(st.get("ams", {}).get("tray_now", "")) == "255":
                    unloaded = True
                    break
        return {
            "sent": sent,
            "verified_unloaded": unloaded,
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
        }

    def load_filament(self, slot_1based: int, target_temp: int = 240, confirmed_by_user: bool = False) -> dict:
        """Loads filament from 1-based AMS slot (1..4) into extruder over local MQTT."""
        if not confirmed_by_user:
            raise PermissionError("SAFETY GATE: load_filament blocked unless confirmed_by_user=True.")
        slot_i = int(slot_1based)
        if not (1 <= slot_i <= 4):
            raise ValueError("slot_1based must be between 1 and 4.")
        temp_i = max(180, min(280, int(target_temp)))
        payload = {
            "print": {
                "sequence_id": self._next_seq(),
                "command": "ams_change_filament",
                "target": slot_i - 1,
                "curr_temp": temp_i,
                "tar_temp": temp_i,
            }
        }
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        return {
            "sent": sent,
            "slot": slot_i,
            "target_temp": temp_i,
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
        }

    def preheat(
        self,
        bed_temp: int = 75,
        nozzle_temp: int = 0,
        exhaust_pct: int = None,
        chamber_temp: int = None,
        confirmed_by_user: bool = False,
    ) -> dict:
        """Sends bounded preheat/heat-soak G-code (M140/M104/M141/M106 P3) over local MQTT."""
        if not confirmed_by_user:
            raise PermissionError("SAFETY GATE: preheat blocked unless confirmed_by_user=True.")
        bed_i = int(bed_temp)
        noz_i = int(nozzle_temp)
        max_bed = int(self.printer_spec.get("max_bed_temp_c", 100))
        max_noz = 300 if self.printer_key == "x2d" else 270
        if not (0 <= bed_i <= max_bed):
            raise ValueError(f"bed_temp must be between 0 and {max_bed} °C on {self.printer_spec['display_name']}.")
        if not (0 <= noz_i <= max_noz):
            raise ValueError(f"nozzle_temp must be between 0 and {max_noz} °C on {self.printer_spec['display_name']}.")
        lines = [f"M140 S{bed_i}", f"M104 S{noz_i}"]
        ch_val = None
        if chamber_temp is not None:
            ch_val = int(chamber_temp)
            max_ch = int(self.printer_spec.get("max_chamber_temp_c", 0))
            if ch_val > 0 and not self.printer_spec.get("has_chamber_heater"):
                raise ValueError(
                    f"Active chamber heating is not supported on {self.printer_spec['display_name']} (requires Bambu Lab X2D)."
                )
            if not (0 <= ch_val <= max_ch):
                raise ValueError(f"chamber_temp must be between 0 and {max_ch} °C on {self.printer_spec['display_name']}.")
            lines.append(f"M141 S{ch_val}")
        if exhaust_pct is not None:
            pwm = int(round(max(0, min(100, int(exhaust_pct))) * 255 / 100))
            lines.append(f"M106 P3 S{pwm}")
        gcode_str = "\n".join(lines) + "\n"
        payload = {"print": {"sequence_id": self._next_seq(), "command": "gcode_line", "param": gcode_str}}
        self._last_cmd_ack = None
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        return {
            "sent": sent,
            "printer": self.printer_key,
            "bed_temp": bed_i,
            "nozzle_temp": noz_i,
            "chamber_temp": ch_val,
            "exhaust_pct": exhaust_pct,
            "gcode": gcode_str.strip(),
            "err_code": err_code,
            "error": self._format_mqtt_err(err_code) if err_code else None,
        }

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
        local_3mf_path: str = None,
        force_skip_preflight: bool = False,
    ) -> bool:
        """
        Starts a print from the P1S SD card over MQTT.
        SAFETY GATE: Raises PermissionError unless confirmed_by_user=True, and enforces
        preflight checks (nozzle/material/idle/drying) unless force_skip_preflight=True.
        """
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: Physical print start blocked unless confirmed_by_user=True "
                "after verifying the PEI bed is clear and AMS spools match."
            )

        filename_on_sd = _sanitize_sd_path(filename_on_sd)
        eff_mapping = list(ams_mapping) if ams_mapping is not None else ([0] if use_ams else [254])

        if not force_skip_preflight:
            if local_3mf_path:
                pf = self.preflight_check(local_3mf_path, ams_mapping=eff_mapping, plate_index=plate_index)
                if not pf.get("passed"):
                    raise RuntimeError(
                        "SAFETY GATE: Preflight check failed before start_print: "
                        + "; ".join(pf.get("blockers") or ["unknown blocker"])
                    )
            else:
                summ = self.get_formatted_summary()
                if not summ.get("reachable", True):
                    raise RuntimeError("SAFETY GATE: Printer MQTT unreachable; refusing to start print.")
                st = str(summ.get("state", "UNKNOWN")).upper()
                if st not in ("IDLE", "FINISH", "FAILED"):
                    raise RuntimeError(f"SAFETY GATE: Printer is currently busy (state={st}).")
                if summ.get("ams_drying_active"):
                    raise RuntimeError("SAFETY GATE: AMS drying is active; stop drying before starting a print.")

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
                    "ams_mapping": eff_mapping,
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
        sent = self._publish_mqtt_command(payload)
        ack = getattr(self, "_last_cmd_ack", None)
        err_code = ack.get("err_code") if isinstance(ack, dict) else None
        if _is_mqtt_error(err_code):
            print(f"[!] {self._format_mqtt_err(err_code)}", file=sys.stderr)
            return False
        return sent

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
        auto_unload: bool = False,
        allow_ams_ht: bool = False,
        verify_after_sec: float = 2.0,
    ) -> dict:
        """
        Starts filament drying on an AMS 2 Pro (<=65 °C) / AMS HT (<=85 °C) unit over local MQTT.
        SAFETY GATES:
        - Requires confirmed_by_user=True.
        - Caps temperature at 65 °C unless allow_ams_ht=True.
        - Refuses >50 °C drying if ANY slot in the target AMS unit contains PLA (Tg ~55-60 °C).
        - Does NOT prematurely mark spools as dried in spool_ledger when starting the cycle.
        """
        if not confirmed_by_user:
            raise PermissionError(
                "SAFETY GATE: AMS drying start blocked unless confirmed_by_user=True."
            )

        temp_i = int(temp)
        cool_i = int(cooling_temp)
        hours_i = int(duration_hours)
        max_temp_c = 85 if allow_ams_ht else 65
        if not (45 <= temp_i <= max_temp_c):
            raise ValueError(
                f"temp must be between 45 and {max_temp_c} °C "
                "(AMS 2 Pro hardware cap is 65 °C; pass allow_ams_ht=True only for AMS HT)"
            )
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
            ams_data = st.get("ams", {}) or {}
            ams_list = ams_data.get("ams", []) or []
            if not ams_list:
                raise RuntimeError("No AMS unit reported in printer telemetry.")

            # PLA thermal-meltdown guard across all slots in target AMS unit (live MQTT + local ledger)
            if temp_i > 50:
                target_unit = next((u for u in ams_list if _safe_int(u.get("id"), 0) == int(ams_id)), ams_list[0])
                pla_slots = []
                for t in target_unit.get("tray", []) or []:
                    t_idx = _safe_int(t.get("id"), -1)
                    slot_num = int(ams_id) * 4 + t_idx + 1 if t_idx >= 0 else "?"
                    mat_txt = f"{t.get('tray_type', '')} {t.get('tray_sub_brands', '')}".upper()
                    if "PLA" in mat_txt:
                        pla_slots.append(f"Slot {slot_num} ({mat_txt.strip()})")
                    elif spool_ledger is not None and isinstance(slot_num, int) and 1 <= slot_num <= 4:
                        le = spool_ledger.get_slot(slot_num, path=self.ledger_path)
                        if le and le.get("status", "loaded") == "loaded" and "PLA" in str(le.get("material", "")).upper():
                            pla_slots.append(f"Slot {slot_num} (Ledger: {le.get('name')})")
                if pla_slots:
                    raise RuntimeError(
                        f"SAFETY GATE: Refusing {temp_i} °C drying in AMS {ams_id} because PLA is loaded in "
                        f"{', '.join(pla_slots)} (PLA softens/welds above 50 °C!). "
                        "Unload PLA spool(s) first or lower drying temperature to <=50 °C."
                    )

            tray_now = str(ams_data.get("tray_now", "255"))
            if rotate_tray and tray_now != "255":
                if auto_unload:
                    print(f"[*] Filament loaded (tray_now={tray_now}) — auto-unloading before drying...")
                    u_res = self.unload_filament(confirmed_by_user=True, wait_timeout_s=95.0)
                    if not u_res.get("verified_unloaded"):
                        raise RuntimeError(
                            f"Auto-unload did not complete within 95s (err={u_res.get('error')}). "
                            "Verify extruder state before starting drying."
                        )
                else:
                    raise RuntimeError(
                        f"Filament is currently loaded (tray_now={tray_now}). "
                        "Unload filament before drying with tray rotation (or pass --auto-unload / --no-rotate)."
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
        has_err = _is_mqtt_error(err_code)
        result = {
            "sent": sent and not has_err,
            "verified_active": False,
            "dry_time_min": 0,
            "ams_temp": None,
            "err_code": err_code if has_err else None,
            "error": self._format_mqtt_err(err_code) if has_err else None,
            "note": f"Run 'python scripts/spool_ledger.py mark-dried --temp {temp_i} --hours {hours_i}' after drying completes.",
            "payload": payload,
        }
        if sent and not has_err and verify_after_sec > 0:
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
        Verifies P1S reachability, sliced archive, idle state, nozzle diameter, active drying,
        AMS / external spool material compatibility, humidity index (>=3 for hygroscopic),
        and estimated remaining spool weight against a target .gcode.3mf before starting a print.
        """
        plate_info = inspect_3mf_plate(path_to_3mf, plate_index=plate_index)
        summary = self.get_formatted_summary()
        blockers = []
        warnings = list(summary.get("warnings", []))

        if not summary.get("reachable", True):
            blockers.append("Printer MQTT unreachable — cannot verify hardware state.")

        if not plate_info.get("sliced"):
            blockers.append(
                f"'{Path(path_to_3mf).name}' is NOT sliced (missing Metadata/slice_info.config); "
                "slice via Bambu Studio before printing."
            )

        state = str(summary.get("state", "UNKNOWN")).upper()
        if state not in ("IDLE", "FINISH", "FAILED"):
            blockers.append(f"Printer is currently busy (state={state}).")

        # Hard Nozzle Diameter Guard (0.4 mm vs 0.6 mm / 0.2 mm / 0.8 mm)
        installed_nozzle = summary.get("nozzle_diameter_mm")
        project_nozzle = plate_info.get("nozzle_diameter_mm")
        if installed_nozzle is not None and project_nozzle is not None:
            if abs(float(installed_nozzle) - float(project_nozzle)) > 0.05:
                blockers.append(
                    f"NOZZLE MISMATCH: Printer has {installed_nozzle:.1f} mm nozzle installed, "
                    f"but '{Path(path_to_3mf).name}' was sliced for {project_nozzle:.1f} mm!"
                )

        ams_slots = summary.get("ams_slots", [])
        slot_by_idx = {
            (int(s["slot"]) - 1): s for s in ams_slots if str(s.get("slot")).isdigit()
        }
        if summary.get("external_spool"):
            slot_by_idx[254] = summary["external_spool"]

        req_filaments = plate_info.get("filaments", [])
        mapping = list(ams_mapping) if ams_mapping is not None else list(range(max(1, len(req_filaments))))

        hum_raw = summary.get("ams_humidity")
        try:
            hum_int = int(hum_raw)
        except (ValueError, TypeError):
            hum_int = None

        if summary.get("ams_drying_active"):
            blockers.append(
                f"AMS drying is currently ACTIVE ({summary.get('ams_dry_time_min')} min left @ "
                f"{summary.get('ams_temp')}°C) — stop drying before starting a print."
            )

        hygroscopic_types = ("PETG", "ABS", "ASA", "PA", "NYLON", "PC", "TPU")
        for idx, fil in enumerate(req_filaments):
            req_type = str(fil.get("type", "")).upper()
            req_g = float(fil.get("used_g", 0.0))
            if req_g <= 0.0:
                continue
            ext_idx = (int(fil["id"]) - 1) if fil.get("id") and int(fil["id"]) >= 1 else idx
            if ext_idx >= len(mapping):
                blockers.append(f"ams_mapping (len={len(mapping)}) does not cover extruder #{ext_idx + 1} ({req_type}).")
                continue
            slot_idx = int(mapping[ext_idx])
            slot_label = "External Spool (254)" if slot_idx == 254 else f"AMS Slot {slot_idx + 1}"
            slot = slot_by_idx.get(slot_idx)
            if not slot:
                blockers.append(f"Required filament #{ext_idx + 1} ({req_type}) mapped to missing {slot_label}.")
                continue

            loaded_mat = str(slot.get("material", "")).upper()
            loaded_type = str(slot.get("tray_type", "")).upper()
            if loaded_type == "EMPTY" or loaded_mat == "EMPTY":
                if slot.get("ledger_status") in ("unloaded", "staged", "reserve") and slot.get("ledger_profile"):
                    blockers.append(
                        f"{slot_label} is physically empty — load your staged spool "
                        f"({slot.get('ledger_profile')}, {slot.get('ledger_remaining_g')} g) first!"
                    )
                else:
                    blockers.append(f"{slot_label} is empty (need {req_type}).")
                continue

            if not _material_family_match(req_type, loaded_mat, loaded_type):
                blockers.append(
                    f"{slot_label} material mismatch: loaded '{slot.get('material')}', "
                    f"project requires '{fil.get('type')}'."
                )

            if slot_idx != 254 and any(h in req_type for h in hygroscopic_types) and hum_int is not None and hum_int <= 2:
                blockers.append(
                    f"AMS humidity too high (Index {hum_int}/5, {summary.get('ams_humidity_grade')}) "
                    f"for hygroscopic material '{fil.get('type')}'."
                )

            rem_str = str(slot.get("remaining_pct", ""))
            tray_wt = float(slot.get("tray_weight_g", 1000.0) or 1000.0)
            if rem_str.endswith("%") and rem_str[:-1].isdigit() and req_g > 0:
                rem_g = int(rem_str[:-1]) * tray_wt / 100.0
                if rem_g < req_g * 1.10:
                    warnings.append(
                        f"{slot_label} has ~{rem_g:.0f} g remaining ({rem_str} of {tray_wt:.0f} g), "
                        f"while job needs {req_g:.1f} g (+10% safety margin)."
                    )
            elif req_g > 0 and slot.get("ledger_remaining_g") is not None:
                rem_g = float(slot["ledger_remaining_g"])
                if rem_g < req_g:
                    blockers.append(
                        f"Local Spool Ledger: {slot_label} ({slot.get('ledger_profile')}) has only "
                        f"{rem_g:.1f} g left, while job requires {req_g:.1f} g!"
                    )
                elif rem_g < req_g * 1.10:
                    warnings.append(
                        f"Local Spool Ledger: {slot_label} has {rem_g:.1f} g remaining, "
                        f"tight for {req_g:.1f} g job (+10% safety margin)."
                    )

        return {
            "passed": len(blockers) == 0,
            "state": state,
            "installed_nozzle_mm": installed_nozzle,
            "project_nozzle_mm": project_nozzle,
            "ams_humidity": hum_raw,
            "ams_humidity_grade": summary.get("ams_humidity_grade"),
            "ams_mapping": mapping,
            "blockers": blockers,
            "warnings": warnings,
            "plate_info": plate_info,
            "ams_slots": ams_slots,
        }

    def watch_print(
        self,
        interval_s: float = 30.0,
        wait_cool_below: float = 40.0,
        snapshot_first_layer: bool = False,
        snapshot_every_pct: int = 0,
        notify: bool = True,
        max_minutes: float = 0.0,
        job_3mf: str = None,
        ams_mapping: list[int] = None,
        plate_index: int = 1,
        auto_deduct: bool = True,
        spaghetti_watch: bool = False,
        spaghetti_threshold: float = 0.72,
        spaghetti_auto_pause: bool = False,
        spaghetti_model: str = None,
    ) -> dict:
        """
        Polls P1S telemetry during an active print, logging progress/layers, alerting on M400 PAUSE,
        HMS errors, optional local offline spaghetti/detachment detection, auto-deducting used
        filament in spool_ledger on FINISH/FAILED (only if an active print was observed),
        logging print history, and waiting until Textured PEI cools < wait_cool_below.
        """
        start_ts = time.time()
        seen_hms = set()
        last_state = None
        saw_active_print = False
        peak_progress_pct = 0
        first_layer_snapped = False
        first_layer_path = None
        last_snap_pct = -1
        prev_watch_frame = None
        rolling_frames: list[Path] = []
        max_rolling_frames = 10
        consec_spaghetti = 0
        max_spaghetti_score = 0.0
        deduction_results = []
        history_recorded = False
        events = []
        watch_dir = Path(__file__).resolve().parent.parent / "work" / "watch_frames"
        watch_dir.mkdir(parents=True, exist_ok=True)
        if spaghetti_auto_pause and not spaghetti_model and not os.getenv("SPAGHETTI_ONNX_MODEL", "").strip():
            print(
                "[!] WARNING: --spaghetti-auto-pause enabled with heuristic OpenCV backend (no ONNX model); "
                "consider alert-only mode until validated on your lighting."
            )
        if spaghetti_watch and self.printer_spec.get("has_onboard_ai_cam"):
            print(
                f"[*] Note: {self.printer_spec['display_name']} includes native onboard NPU AI spaghetti detection "
                "(running local vision guard alongside onboard AI)."
            )
        print(
            f"[*] Watching {self.printer_spec['display_name']} (interval={interval_s}s, cool_target<{wait_cool_below}°C, "
            f"spaghetti_watch={'ON' if spaghetti_watch else 'OFF'})..."
        )

        def _register_rolling_frame(frame_path: str):
            p = Path(frame_path)
            rolling_frames.append(p)
            while len(rolling_frames) > max_rolling_frames:
                old = rolling_frames.pop(0)
                if str(old) != str(first_layer_path) and str(old) != str(prev_watch_frame):
                    try:
                        old.unlink(missing_ok=True)
                    except OSError:
                        pass

        def _finalize_job_accounting(final_st: str, final_pct: int, task_name: str):
            nonlocal deduction_results, history_recorded
            if history_recorded:
                return
            if not saw_active_print:
                print(f"    [*] Printer was already in '{final_st}' when watch started — skipping auto-deduct to avoid double-counting.")
                history_recorded = True
                return
            history_recorded = True
            eff_pct = 100 if final_st == "FINISH" else max(peak_progress_pct, final_pct)
            used_total_g = 0.0
            if auto_deduct and job_3mf and spool_ledger is not None:
                try:
                    scale = 1.0 if final_st == "FINISH" else max(0.05, float(eff_pct) / 100.0)
                    deduction_results = spool_ledger.deduct_from_3mf(
                        job_3mf,
                        ams_mapping=ams_mapping,
                        plate_index=plate_index,
                        scale_factor=scale,
                        path=self.ledger_path,
                    )
                    used_total_g = round(sum(float(r.get("used_g", 0.0)) for r in deduction_results), 2)
                    print(f"    [+] Spool Ledger auto-deducted {used_total_g:.1f} g ({final_st}, scale={scale:.2f})")
                except Exception as exc:
                    print(f"    [!] Spool Ledger auto-deduct skipped: {exc}")
            if spool_ledger is not None:
                try:
                    spool_ledger.record_print_job(
                        job_name=Path(job_3mf).name if job_3mf else str(task_name or "unknown"),
                        status=final_st,
                        progress_pct=eff_pct,
                        duration_min=(time.time() - start_ts) / 60.0,
                        used_g=used_total_g,
                        hms_codes=sorted(seen_hms),
                        first_layer_snapshot=first_layer_path,
                        spaghetti_max_score=max_spaghetti_score,
                    )
                except Exception:
                    pass

        while True:
            if max_minutes > 0 and (time.time() - start_ts) >= max_minutes * 60.0:
                print("[*] Watch time limit reached.")
                break

            try:
                summ = self.get_formatted_summary()
            except Exception as exc:
                print(f"[{time.strftime('%H:%M:%S')}] [!] Transient telemetry error: {exc}; retrying...")
                time.sleep(max(2.0, float(interval_s)))
                continue

            if not summ.get("reachable", True):
                print(f"[{time.strftime('%H:%M:%S')}] [!] Printer MQTT temporarily unreachable; retrying...")
                time.sleep(max(2.0, float(interval_s)))
                continue

            st = str(summ.get("state", "UNKNOWN")).upper()
            pct = int(summ.get("progress_percent", 0) or 0)
            if st in ("RUNNING", "PREPARE", "PAUSE"):
                saw_active_print = True
                peak_progress_pct = max(peak_progress_pct, pct)
            rem = summ.get("remaining_time_minutes", 0)
            layer = summ.get("layer_num", 0)
            tot_l = summ.get("total_layer_num", 0)
            noz = summ["temperatures"]["nozzle_actual"]
            bed = summ["temperatures"]["bed_actual"]
            ts_str = time.strftime("%H:%M:%S")
            print(
                f"[{ts_str}] {st} ({summ.get('stage_name')}) | {pct}% | Layer {layer}/{tot_l} | "
                f"ETA {rem}m | Noz {noz}°C | Bed {bed}°C"
            )

            for ha in summ.get("hms_alerts", []):
                code = ha["code"]
                if code not in seen_hms:
                    seen_hms.add(code)
                    msg = f"HMS [{ha['severity']}] {code}: {ha['description']}"
                    print(f"    [!] {msg}")
                    events.append({"ts": ts_str, "event": "hms", "detail": ha})
                    if notify:
                        send_notification("P1S HMS Alert", msg)

            if st == "RUNNING":
                captured_now = None
                if snapshot_first_layer and not first_layer_snapped and layer >= 1:
                    snap_p = str(watch_dir / f"layer1_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
                    cap = self.capture_camera_frame(snap_p)
                    first_layer_snapped = True
                    events.append({"ts": ts_str, "event": "snapshot_layer1", "detail": cap})
                    if cap.get("success"):
                        first_layer_path = snap_p
                        captured_now = snap_p
                        print(f"    [+] First-layer snapshot saved: {snap_p}")
                if snapshot_every_pct > 0 and pct >= last_snap_pct + snapshot_every_pct:
                    snap_p = str(watch_dir / f"pct{pct}_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
                    cap = self.capture_camera_frame(snap_p)
                    last_snap_pct = pct
                    events.append({"ts": ts_str, "event": f"snapshot_{pct}pct", "detail": cap})
                    if cap.get("success"):
                        captured_now = snap_p
                        _register_rolling_frame(snap_p)
                elif spaghetti_watch and captured_now is None and layer >= 2:
                    snap_p = str(watch_dir / f"guard_L{layer}_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
                    cap = self.capture_camera_frame(snap_p)
                    if cap.get("success"):
                        captured_now = snap_p
                        _register_rolling_frame(snap_p)

                if spaghetti_watch and captured_now:
                    try:
                        vis = analyze_camera_frame_for_failure(
                            captured_now,
                            prev_img_path=prev_watch_frame,
                            onnx_model_path=spaghetti_model,
                            threshold=spaghetti_threshold,
                        )
                        prev_watch_frame = captured_now
                        score = float(vis.get("anomaly_score", 0.0))
                        max_spaghetti_score = max(max_spaghetti_score, score)
                        if vis.get("suspected_failure"):
                            consec_spaghetti += 1
                            msg = (
                                f"Local Vision Guard ({vis['backend']}): anomaly={score:.2f} "
                                f"(consecutive={consec_spaghetti}/2) at Layer {layer}/{tot_l}"
                            )
                            print(f"    [!] {msg}")
                            events.append({"ts": ts_str, "event": "spaghetti_alert", "detail": vis})
                            if notify:
                                send_notification("P1S Print Anomaly Alert", msg)
                            if spaghetti_auto_pause and consec_spaghetti >= 2:
                                ok_p = self.control_print("pause", confirmed_by_user=True)
                                consec_spaghetti = 0
                                p_msg = f"Auto-paused print after 2 consecutive high-anomaly frames (pause_sent={ok_p})."
                                print(f"    [!] {p_msg}")
                                events.append({"ts": ts_str, "event": "spaghetti_auto_pause", "detail": p_msg})
                                if notify:
                                    send_notification("P1S Auto-Paused", p_msg)
                        else:
                            consec_spaghetti = 0
                    except Exception as exc:
                        print(f"    [!] Vision Guard error: {exc}")

            if st != last_state:
                if st == "PAUSE":
                    msg = f"Print PAUSED at Layer {layer}/{tot_l} ({summ.get('stage_name')}) — ready for magnet/nut insert or inspection."
                    print(f"    [!] {msg}")
                    events.append({"ts": ts_str, "event": "pause", "detail": msg})
                    if notify:
                        send_notification("P1S Print Paused", msg)
                elif st in ("FINISH", "FAILED"):
                    msg = f"Print {st}: {summ.get('current_task')} (Bed {bed}°C)"
                    print(f"    [+] {msg}")
                    events.append({"ts": ts_str, "event": st.lower(), "detail": msg})
                    _finalize_job_accounting(st, pct, summ.get("current_task"))
                    if notify:
                        send_notification(f"P1S Print {st}", msg)
                    if st == "FINISH" and wait_cool_below > 0:
                        try:
                            if bed is not None and float(bed) < wait_cool_below:
                                cool_msg = f"Textured PEI cooled to {bed}°C (< {wait_cool_below}°C) — safe to detach PETG part."
                                print(f"    [+] {cool_msg}")
                                events.append({"ts": ts_str, "event": "bed_cooled", "detail": cool_msg})
                                if notify:
                                    send_notification("P1S Bed Safe to Remove", cool_msg)
                                break
                        except (ValueError, TypeError):
                            break
                    else:
                        break
                elif st == "IDLE" and last_state in ("RUNNING", "PAUSE", "PREPARE"):
                    events.append({"ts": ts_str, "event": "idle"})
                    break
                last_state = st
            elif st == "FINISH" and wait_cool_below > 0:
                try:
                    if bed is not None and float(bed) < wait_cool_below:
                        cool_msg = f"Textured PEI cooled to {bed}°C (< {wait_cool_below}°C) — safe to detach PETG part."
                        print(f"    [+] {cool_msg}")
                        events.append({"ts": ts_str, "event": "bed_cooled", "detail": cool_msg})
                        if notify:
                            send_notification("P1S Bed Safe to Remove", cool_msg)
                        break
                except (ValueError, TypeError):
                    break

            time.sleep(max(2.0, float(interval_s)))

        return {
            "final_state": last_state,
            "deductions": deduction_results,
            "max_spaghetti_score": round(max_spaghetti_score, 4),
            "events": events,
        }


def main():
    parser = argparse.ArgumentParser(description="Bambu Lab P1S CLI Tool")
    parser.add_argument(
        "command",
        choices=[
            "status", "ams", "json", "upload", "ls", "sd-rm", "sd-cleanup",
            "camera", "check-frame", "light", "control", "speed", "unload", "load", "preheat",
            "start-print", "dry", "dry-stop", "inspect-3mf", "skip", "preflight", "watch",
        ],
        help="Action to execute",
    )
    parser.add_argument("--file", help="Local file to upload or SD filename to start/delete", default=None)
    parser.add_argument("--dir", default="/", help="SD directory for 'ls' / 'sd-cleanup'")
    parser.add_argument("--keep-latest", type=int, default=10, help="Number of recent SD files to keep in 'sd-cleanup'")
    parser.add_argument("--apply", action="store_true", help="Actually delete files in 'sd-cleanup' (default is dry-run)")
    parser.add_argument("--out", default=None, help="Output image path for 'camera'")
    parser.add_argument("--state", choices=["on", "off"], default="on", help="State for 'light'")
    parser.add_argument("--action", choices=["pause", "resume", "stop"], default=None, help="Action for 'control'")
    parser.add_argument("--speed", default=None, help="Print speed for 'speed': silent|standard|sport|ludicrous (or 1..4)")
    parser.add_argument("--slot", type=int, choices=[1, 2, 3, 4], default=1, help="1-based AMS slot for 'load'")
    parser.add_argument("--bed-temp", type=int, default=75, help="Target bed temp °C for 'preheat'")
    parser.add_argument("--nozzle-temp", type=int, default=0, help="Target nozzle temp °C for 'preheat' / 'load'")
    parser.add_argument("--chamber-temp", type=int, default=None, help="Active chamber temp °C for 'preheat' (X2D only, 0-65)")
    parser.add_argument("--exhaust-pct", type=int, default=None, help="Chamber exhaust fan %% for 'preheat'")
    parser.add_argument("--wait-unload", type=float, default=0.0, help="Seconds to wait for unload verification")
    parser.add_argument("--ams-mapping", default="0", help="Comma-separated 0-based AMS slot indices (e.g. 0,1)")
    parser.add_argument("--no-bed-leveling", action="store_true", help="Disable ABL on 'start-print' (for rapid repeat prints)")
    parser.add_argument("--timelapse", action="store_true", help="Enable timelapse recording on 'start-print'")
    parser.add_argument("--bed-type", default="textured_plate", help="Bed type for 'start-print' (default: textured_plate)")
    parser.add_argument("--external-spool", action="store_true", help="Print from external rear spool instead of AMS")
    parser.add_argument("--ids", default=None, help="Comma-separated object identify_id values for 'skip'")
    parser.add_argument("--names", default=None, help="Comma-separated object names to resolve from --file for 'skip'")
    parser.add_argument("--plate", type=int, default=1, help="Target plate index for 'inspect-3mf' / 'preflight' / 'start-print'")
    parser.add_argument("--preset", choices=sorted(DRYING_PRESETS.keys()), default=None, help="Drying preset for 'dry'")
    parser.add_argument("--temp", type=int, default=None, help="Target AMS drying temperature in °C (45-85)")
    parser.add_argument("--cooling-temp", type=int, default=None, help="Post-drying cooling temperature in °C")
    parser.add_argument("--hours", type=int, default=None, help="Drying duration in integer hours (1-24)")
    parser.add_argument("--ams-id", type=int, default=0, help="Target AMS unit index (default: 0)")
    parser.add_argument("--no-rotate", action="store_true", help="Disable spool rotation during drying")
    parser.add_argument("--auto-unload", action="store_true", help="Auto-unload active filament before drying with rotation")
    parser.add_argument("--skip-precheck", action="store_true", help="Skip pre-dry printer state & tray_now check")
    parser.add_argument("--allow-ams-ht", action="store_true", help="Allow >65 °C drying temperatures (AMS HT only; AMS 2 Pro max is 65 °C)")
    parser.add_argument("--local-3mf", default=None, help="Optional local .gcode.3mf path to preflight-verify before 'start-print'")
    parser.add_argument("--force-skip-preflight", action="store_true", help="Skip preflight checks on 'start-print' (unsafe)")
    parser.add_argument("--interval", type=float, default=30.0, help="Polling interval in seconds for 'watch'")
    parser.add_argument("--wait-cool-below", type=float, default=40.0, help="Wait until bed cools below °C after FINISH (0 to disable)")
    parser.add_argument("--snapshot-first-layer", action="store_true", help="Capture camera frame on Layer 1 during 'watch'")
    parser.add_argument("--snapshot-every-pct", type=int, default=0, help="Capture camera frame every N%% during 'watch'")
    parser.add_argument("--no-notify", action="store_true", help="Disable desktop/Telegram notifications in 'watch'")
    parser.add_argument("--max-minutes", type=float, default=0.0, help="Optional max watch duration in minutes (0 = unlimited)")
    parser.add_argument("--no-auto-deduct", dest="auto_deduct", action="store_false", default=True, help="Disable auto Spool Ledger deduction when 'watch' ends")
    parser.add_argument("--spaghetti-watch", action="store_true", help="Enable local offline OpenCV/ONNX failure detection during 'watch'")
    parser.add_argument("--spaghetti-threshold", type=float, default=0.72, help="Anomaly threshold in [0..1] for spaghetti alerts")
    parser.add_argument("--spaghetti-auto-pause", action="store_true", help="Auto-pause after 2 consecutive high-anomaly frames (requires --confirm-user-approved)")
    parser.add_argument("--spaghetti-model", default=None, help="Optional local ONNX spaghetti model path (overrides SPAGHETTI_ONNX_MODEL)")
    parser.add_argument("--prev-frame", default=None, help="Optional previous camera frame for 'check-frame' delta comparison")
    parser.add_argument("--confirm-user-approved", action="store_true", help="Explicit confirmation flag required for physical/destructive commands")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer profile (defaults to DEFAULT_PRINTER or p1s)")
    parser.add_argument("--ip", default=None, help="Override Printer IP address")
    args = parser.parse_args()

    if args.command == "inspect-3mf":
        if not args.file:
            print("[!] Specify --file <project.3mf>", file=sys.stderr)
            sys.exit(1)
        info = inspect_3mf_plate(args.file, plate_index=args.plate)
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return

    if args.command == "check-frame":
        if not args.file:
            print("[!] Specify --file <camera_frame.jpg>", file=sys.stderr)
            sys.exit(1)
        vis = analyze_camera_frame_for_failure(
            args.file,
            prev_img_path=args.prev_frame,
            onnx_model_path=args.spaghetti_model,
            threshold=args.spaghetti_threshold,
        )
        print(json.dumps(vis, indent=2, ensure_ascii=False))
        sys.exit(2 if vis.get("suspected_failure") else 0)

    client = BambuP1SClient(ip=args.ip, printer=args.printer)

    if args.command == "status":
        summ = client.get_formatted_summary()
        print(f"\n=== {summ.get('printer', 'Bambu Lab P1S').upper()} TELEMETRY ===")
        fw_str = summ.get("firmware_version", "Unknown")
        ams_fw = ", ".join(summ.get("ams_firmware") or [])
        print(f"Firmware:      {fw_str}" + (f" | {ams_fw}" if ams_fw else ""))
        print(f"Status:        {summ['state']} ({summ.get('stage_name')}) | Speed: {summ.get('speed_label')}")
        print(f"Task:          {summ['current_task']}")
        print(f"Progress:      {summ['progress_percent']}% | Layer {summ.get('layer_num', 0)}/{summ.get('total_layer_num', 0)} (Remaining: {summ['remaining_time_minutes']} min)")
        nozzles_list = summ.get("nozzles_mm") or []
        if len(nozzles_list) > 1:
            noz_info = f"Dual {' / '.join(f'{n}mm' for n in nozzles_list)} ({summ['nozzle_type']})"
        elif summ.get("nozzle_diameter_mm"):
            noz_info = f"{summ['nozzle_diameter_mm']}mm ({summ['nozzle_type']})"
        else:
            noz_info = "N/A"
        print(f"Nozzle:        {noz_info} | Temp: {summ['temperatures']['nozzle_actual']}°C (Target: {summ['temperatures']['nozzle_target']}°C)")
        bed_badge = " [SAFE TO REMOVE <40°C]" if summ.get("bed_safe_to_remove") else ""
        print(f"Bed Temp:      {summ['temperatures']['bed_actual']}°C (Target: {summ['temperatures']['bed_target']}°C){bed_badge}")
        ch_tgt = summ["temperatures"].get("chamber_target")
        ch_tgt_str = f" (Target: {ch_tgt}°C)" if ch_tgt not in (None, 0, "0") else ""
        print(f"Chamber Temp:  {summ['temperatures']['chamber']}°C{ch_tgt_str} | WiFi: {summ['wifi_signal']}")
        print(
            f"AMS Temp/Hum:  {summ['ams_temp']}°C / Index {summ['ams_humidity']}/5 "
            f"({summ['ams_humidity_grade']}, RH: {summ['ams_humidity_rh_pct']})"
        )
        dry_str = f"ACTIVE ({summ['ams_dry_time_min']} min left)" if summ.get("ams_drying_active") else "Idle"
        tn_raw = str(summ.get("ams_tray_now", "255"))
        if tn_raw == "255":
            tray_str = "Unloaded (255)"
        elif tn_raw == "254":
            tray_str = "External Spool (254)"
        elif tn_raw.isdigit():
            tray_str = f"Slot {int(tn_raw) + 1}"
        else:
            tray_str = tn_raw
        print(f"AMS Drying:    {dry_str} | Extruder Tray: {tray_str}")
        print("\n--- AMS Filament Slots ---")
        for s in summ["ams_slots"]:
            k_tag = "cal" if s.get("k_calibrated") else "default-uncal"
            led_str = f" | Ledger: {s['ledger_profile']} ({s['ledger_remaining_g']}g)" if s.get("ledger_profile") else ""
            print(
                f"  Slot {s['slot']}: {s['material']} ({s.get('tray_info_idx') or '-'}) | "
                f"Color: {s['color_hex']} | Remaining: {s['remaining_pct']} | K: {s['k_factor']} ({k_tag}){led_str}"
            )
        if summ.get("hms_alerts"):
            print("\n--- HMS Alerts ---")
            for ha in summ["hms_alerts"]:
                print(f"  [{ha['severity']}] {ha['code']}: {ha['description']}")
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

    elif args.command == "sd-rm":
        if not args.file:
            print("[!] Specify --file <remote_sd_filename>", file=sys.stderr)
            sys.exit(1)
        res = client.delete_sd_file(args.file, confirmed_by_user=args.confirm_user_approved)
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.command == "sd-cleanup":
        res = client.cleanup_sd(
            directory=args.dir,
            keep_latest=args.keep_latest,
            dry_run=not args.apply,
            confirmed_by_user=args.confirm_user_approved,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.command == "upload":
        if not args.file:
            print("[!] Specify --file path", file=sys.stderr)
            sys.exit(1)
        client.upload_file_ftps(args.file, confirmed_by_user=args.confirm_user_approved)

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
        ok = client.control_print(args.action, confirmed_by_user=args.confirm_user_approved)
        print(f"[+] Print control '{args.action}': {'OK' if ok else 'FAILED'}")
        if not ok:
            sys.exit(1)

    elif args.command == "speed":
        if not args.speed:
            print("[!] Specify --speed silent|standard|sport|ludicrous", file=sys.stderr)
            sys.exit(1)
        res = client.set_speed(args.speed, confirmed_by_user=args.confirm_user_approved)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "unload":
        res = client.unload_filament(confirmed_by_user=args.confirm_user_approved, wait_timeout_s=args.wait_unload)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "load":
        res = client.load_filament(
            slot_1based=args.slot,
            target_temp=args.nozzle_temp if args.nozzle_temp > 0 else 240,
            confirmed_by_user=args.confirm_user_approved,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "preheat":
        res = client.preheat(
            bed_temp=args.bed_temp,
            nozzle_temp=args.nozzle_temp,
            exhaust_pct=args.exhaust_pct,
            chamber_temp=args.chamber_temp,
            confirmed_by_user=args.confirm_user_approved,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("sent") or res.get("err_code"):
            sys.exit(1)

    elif args.command == "start-print":
        if not args.file:
            print("[!] Specify --file <sd_filename.gcode.3mf>", file=sys.stderr)
            sys.exit(1)
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()]
        ok = client.start_print(
            args.file,
            confirmed_by_user=args.confirm_user_approved,
            plate_index=args.plate,
            bed_type=args.bed_type,
            timelapse=args.timelapse,
            bed_leveling=not args.no_bed_leveling,
            use_ams=not args.external_spool,
            ams_mapping=mapping,
            local_3mf_path=args.local_3mf,
            force_skip_preflight=args.force_skip_preflight,
        )
        print(f"[+] Start print '{args.file}' (plate={args.plate}, ABL={not args.no_bed_leveling}, timelapse={args.timelapse}): {'SENT' if ok else 'FAILED'}")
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
            auto_unload=args.auto_unload,
            allow_ams_ht=args.allow_ams_ht,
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

    elif args.command == "watch":
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()] if args.ams_mapping else None
        allow_auto_pause = bool(args.spaghetti_auto_pause and args.confirm_user_approved)
        if args.spaghetti_auto_pause and not args.confirm_user_approved:
            print("[!] --spaghetti-auto-pause requires --confirm-user-approved; running in alert-only mode.")
        res = client.watch_print(
            interval_s=args.interval,
            wait_cool_below=args.wait_cool_below,
            snapshot_first_layer=args.snapshot_first_layer,
            snapshot_every_pct=args.snapshot_every_pct,
            notify=not args.no_notify,
            max_minutes=args.max_minutes,
            job_3mf=args.file,
            ams_mapping=mapping,
            plate_index=args.plate,
            auto_deduct=args.auto_deduct,
            spaghetti_watch=args.spaghetti_watch,
            spaghetti_threshold=args.spaghetti_threshold,
            spaghetti_auto_pause=allow_auto_pause,
            spaghetti_model=args.spaghetti_model,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
