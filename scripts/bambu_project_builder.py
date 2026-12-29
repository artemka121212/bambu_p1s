"""
Bambu Studio 3MF Project Builder & Verified Master Slicer
---------------------------------------------------------
Builds a single, zero-warning production .3mf project in output/:
1. DFM & Cavity Audit BEFORE packaging (nozzle-aware 0.4/0.6mm wall checks, blocks plugged
   internal bores & uses cavity-safe Surgical Heal instead of destructive Voxel Remesh!).
2. Smart Auto-Orientation (protects open-top hollow cups & cylindrical threads).
3. Exact Bambu C++ Config Schema Injection: writes every scalar as str and per-extruder/
   per-plate speed/filament setting as list[str], preventing 0xC0000005 CLI crashes!
4. Dual-Nozzle (0.4mm & 0.6mm) + Multi-Slot AMS & True Breakaway --dual Interface:
   injects temperatures, flow_ratio, dual-nozzle pressure_advance + explicit M900 start G-code,
   Spiral Lift Z-hop, 0% Aux fan on PETG, safe flush_volumes_matrix, and 18x28mm cutter zone.
5. Real Bambu Studio CLI Slice Verification (--slice 0) + Deep G-Code Inspector:
   verifies return_code == 0, zero warning_message, M900 presence, Aux fan == 0 on PETG,
   layer-time safety, and extracts true G-code filament grams and print minutes.
6. 6-View Studio & Cavity Cutaway QA Sheet in output/renders/.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

try:
    import spool_ledger
except ImportError:
    spool_ledger = None

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

from auto_orienter import auto_orient_and_save
from dfm_validator import run_dfm_audit
from gcode_inspector import inspect_gcode
from render_visual_qa import render_multiview
from slicer_decision_engine import ENGINEERING_MODES, analyze_user_prompt, resolve_slicing_parameters

BAMBU_STUDIO_PATH = Path(os.getenv("BAMBU_STUDIO_EXE", r"C:\Program Files\Bambu Studio\bambu-studio.exe"))
ORCA_SLICER_PATH = Path(os.getenv("ORCA_SLICER_EXE", r"C:\Program Files\OrcaSlicer\orca-slicer.exe"))
_BAMBU_MACHINE_PROFILES_DIR = BAMBU_STUDIO_PATH.parent / "resources" / "profiles" / "BBL" / "machine"
P1S_START_GCODE_TEMPLATES = {
    "0.2": _BAMBU_MACHINE_PROFILES_DIR / "Bambu Lab P1S 0.2 nozzle template machine_start_gcode.json",
    "0.6": _BAMBU_MACHINE_PROFILES_DIR / "Bambu Lab P1S 0.6 nozzle template machine_start_gcode.json",
    "0.8": _BAMBU_MACHINE_PROFILES_DIR / "Bambu Lab P1S 0.8 nozzle template machine_start_gcode.json",
}
from printer_profiles import (
    PROFILES_DIR as _CANONICAL_PROFILES_DIR,
    discover_filament_profiles,
    get_base_config_path,
    get_envelope,
    get_ledger_path,
    get_printer_spec,
    iter_profile_search_dirs,
    normalize_printer_key,
    resolve_system_filament_id,
)

PROFILES_DIR = _CANONICAL_PROFILES_DIR

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
BASE_P1S_CONFIG_PATH = PROFILES_DIR / "bambu_p1s_04_base_config.json"

# Native Bambu Studio 2.9.2 C++ enum normalizers (verified against BambuStudio.dll)
SCARF_SEAM_MAP = {
    "off": "none",
    "none": "none",
    "contour": "external",
    "external": "external",
    "contour_and_hole": "all",
    "all": "all",
}
FUZZY_SKIN_MAP = {
    "none": "none",
    "outer": "external",
    "external": "external",
    "all": "all",
    "allwalls": "allwalls",
}
IRONING_TYPE_MAP = {
    "off": "no ironing",
    "no ironing": "no ironing",
    "top": "top",
    "topmost": "topmost",
    "all": "solid",
    "solid": "solid",
}
VALID_FUZZY_NOISE = ("classic", "perlin", "billow", "ridgedmulti", "voronoi")


_WINDOWS_CRASH_CODES: dict[int, str] = {
    0xC0000005: "STATUS_ACCESS_VIOLATION",
    0xC0000409: "STATUS_STACK_BUFFER_OVERRUN",
    0xC0000374: "STATUS_HEAP_CORRUPTION",
    0xC00000FD: "STATUS_STACK_OVERFLOW",
    0xC000001D: "STATUS_ILLEGAL_INSTRUCTION",
    0xC0000094: "STATUS_INTEGER_DIVIDE_BY_ZERO",
}


def _format_exit_code(rc: int) -> str:
    """Formats a subprocess exit code, decoding Windows NTSTATUS crash codes when applicable."""
    u32 = int(rc) & 0xFFFFFFFF
    name = _WINDOWS_CRASH_CODES.get(u32)
    if name:
        return f"{rc} (0x{u32:08X} {name})"
    if u32 >= 0x80000000:
        return f"{rc} (0x{u32:08X})"
    return str(rc)


def _format_slicer_failure(
    exe_name: str,
    rc: int,
    stdout: str = "",
    stderr: str = "",
    partial_artifacts: list[str] | None = None,
) -> str:
    parts = [f"{exe_name} CLI exited with code {_format_exit_code(rc)}"]
    err_tail = (stderr or "").strip()[-240:]
    out_tail = (stdout or "").strip()[-240:]
    if err_tail:
        parts.append(f"stderr={err_tail!r}")
    if out_tail:
        parts.append(f"stdout={out_tail!r}")
    if partial_artifacts:
        parts.append(f"partial_artifacts={partial_artifacts}")
    return ": ".join(parts[:2]) if len(parts) == 2 and not out_tail and not partial_artifacts else " | ".join(parts)


def sanitize_x2d_change_filament_gcode(gcode: str, zero_flush: bool = False) -> str:
    """
    Guards against Bambu Studio 02.09.02.65's X2D bug where the [flush_length] placeholder
    can evaluate to uninitialized memory (e.g. 4.48e+15 or >1e+60) on dual-extruder switches,
    emitting corrupt M620.10 L<huge> / SYNC T<huge> G-code or triggering a stack buffer overrun
    (0xC0000409 FAST_FAIL_STACK_COOKIE_CHECK_FAILURE) inside GCodeProcessor.cpp sprintf("%.2f").

    - zero_flush=True (independent dual-nozzle X2D, 0 mm^3 cross-nozzle purge): substitutes exact 0.
    - zero_flush=False (shared-nozzle multi-filament on X2D): bounds-clamps flush_length to [0, 1000] mm
      (IEEE-754 NaN/Inf/negative/absurd uninitialized values all fall back safely to 0).
    """
    gc = str(gcode or "")
    if not gc:
        return gc
    if zero_flush:
        out = gc.replace("[flush_length]", "0")
        out = re.sub(r"\{if\s+flush_length\s*>\s*41\.5\}", "{if 0 > 41.5}", out)
        out = out.replace("{flush_length-41.5}", "0")
        out = out.replace("{flush_length}", "0")
        out = out.replace("{ceil(flush_length / 125) * 5}", "0")
        return out

    safe_expr = "{if flush_length >= 0 && flush_length <= 1000}{flush_length}{else}0{endif}"
    # Single-pass substitution so newly inserted {flush_length} tokens are never double-wrapped!
    repl_map = {
        "[flush_length]": safe_expr,
        "{flush_length-41.5}": "{if flush_length > 41.5 && flush_length <= 1000}{flush_length-41.5}{else}0{endif}",
        "{flush_length}": safe_expr,
        "{ceil(flush_length / 125) * 5}": "{if flush_length > 0 && flush_length <= 1000}{ceil(flush_length / 125) * 5}{else}0{endif}",
    }
    pat = re.compile(
        r"\{if\s+flush_length\s*>\s*41\.5\}|\[flush_length\]|\{flush_length-41\.5\}|\{flush_length\}|\{ceil\(flush_length / 125\) \* 5\}"
    )

    def _sub(m: re.Match) -> str:
        tok = m.group(0)
        if tok.startswith("{if"):
            return "{if flush_length > 41.5 && flush_length <= 1000}"
        return repl_map[tok]

    return pat.sub(_sub, gc)


def _run_slicer_cmd(cmd: list[str], timeout: int = 90) -> tuple[int, str, str, bool]:
    """Runs a slicer CLI subprocess and kills ONLY the spawned child PID on timeout (never global taskkill)."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout or "", stderr or "", False
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout, stderr = "", ""
        return -1, stdout or "", stderr or "", True

PROFILE_ALIASES = {
    "bambu_petg_hf": "black_petg_hf_calibrated",
    "black_petg_hf": "black_petg_hf_calibrated",
    "petg_hf": "black_petg_hf_calibrated",
    "black_petg_hf_calibrated": "black_petg_hf_calibrated",
}


def sanitize_bambu_name(text: str) -> str:
    """Strips Bambu Studio C++ UI forbidden characters: <>:/\\|?*\"."""
    cleaned = text.replace("&quot;", "").replace("&lt;", "").replace("&gt;", "").replace("&amp;", "+")
    cleaned = re.sub(r'[<>:/\\|?*"]', "-", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _hex_luminance(hex_color: str) -> float:
    """Returns perceptual luminance in [0, 1] from #RRGGBB."""
    raw = str(hex_color or "#808080").strip().lstrip("#")
    if len(raw) < 6:
        return 0.5
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
        return 0.299 * r + 0.587 * g + 0.114 * b
    except ValueError:
        return 0.5


def build_custom_gcode_per_layer_xml(
    pause_at_z: list[float] = None,
    color_swaps: list[tuple[float, int]] = None,
    init_layer_height: float = 0.20,
    layer_height: float = 0.20,
) -> bytes | None:
    """
    Generates Bambu Studio Metadata/custom_gcode_per_layer.xml for layer pauses (M400 U1)
    and height-triggered AMS filament swaps.
    """
    if not pause_at_z and not color_swaps:
        return None

    def _snap_z(target_z: float) -> float:
        z_val = max(init_layer_height, float(target_z))
        k = max(0, round((z_val - init_layer_height) / max(layer_height, 0.04)))
        return round(init_layer_height + k * layer_height, 3)

    events = []
    for pz in (pause_at_z or []):
        events.append((_snap_z(pz), "2", "0", "Pause for embedded hardware", "M400 U1"))
    for cz, slot_1b in (color_swaps or []):
        events.append((_snap_z(cz), "1", str(max(1, int(slot_1b))), "", ""))
    events.sort(key=lambda item: (item[0], item[1]))

    root = ET.Element("custom_gcodes_per_print_job")
    plate = ET.SubElement(root, "plate")
    ET.SubElement(plate, "plate_info", id="1")
    for z_top, ev_type, ext_id, extra, gcode in events:
        ET.SubElement(
            plate,
            "layer",
            top_z=f"{z_top:.2f}",
            type=ev_type,
            extruder=ext_id,
            color="",
            extra=extra,
            gcode=gcode,
        )
    ET.SubElement(plate, "mode", value="SingleAsMulti")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# printer_profiles imported at top of module for wheel-safe PROFILES_DIR resolution


def load_base_printer_config(printer: str = None) -> dict:
    cfg_path = get_base_config_path(printer)
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        for k, v in list(raw.items()):
            if isinstance(v, list):
                raw[k] = [str(x) for x in v]
            elif v is not None:
                raw[k] = str(v)
        return raw
    return {}


def load_base_p1s_config() -> dict:
    return load_base_printer_config("p1s")


def set_bambu_cfg(cfg: dict, key: str, value, diff_set: set = None):
    """
    Writes a parameter into Metadata/project_settings.config strictly matching
    Bambu Studio's native C++ JSON schema (str vs list[str] — NEVER raw int/float),
    and records overridden process/filament keys for different_settings_to_system.
    """
    existing = cfg.get(key)
    if isinstance(existing, list):
        n = max(1, len(existing))
        if isinstance(value, list):
            cfg[key] = [str(v) for v in value]
        else:
            cfg[key] = [str(value)] * n
    else:
        if isinstance(value, list):
            cfg[key] = [str(v) for v in value]
        else:
            cfg[key] = str(value)

    if diff_set is not None:
        diff_set.add(key)


def _profile_dirs_to_scan() -> list[Path]:
    override = PROFILES_DIR if PROFILES_DIR != _CANONICAL_PROFILES_DIR else None
    return iter_profile_search_dirs(override_dir=override)


def discover_material_choices() -> list[str]:
    """Dynamically discovers all calibrated profiles/*.json stems and aliases using the shared resolver (R4)."""
    override = PROFILES_DIR if PROFILES_DIR != _CANONICAL_PROFILES_DIR else None
    avail = discover_filament_profiles(override_dir=override)
    names = set(PROFILE_ALIASES.keys()) | set(PROFILE_ALIASES.values()) | set(avail.keys()) | {"auto"}
    return sorted(names)


def apply_fast_start_gcode(start_gcode: str) -> str:
    """
    Safely trims redundant startup routines (repeated vibration sweep & double 50mm flush)
    while preserving homing, AMS load, M412 runout detection, nozzle wipe, ABL gate, and PEI Z-offset.
    """
    gc = str(start_gcode or "")
    gc, n1 = re.subn(
        r";=+\s*mech mode fast check=+\s*.*?;=+\s*f?mech mode fast check=+",
        ";===== FAST_START: skipped redundant mech mode sweep (keeping stored calibration) =====\nM975 S1 ; keep vibration suppression\n",
        gc,
        flags=re.DOTALL | re.IGNORECASE,
    )
    gc, n2 = re.subn(
        r"G92 E0\s*\nG1 E50 F200\s*\nM400\s*\nM104 S\[nozzle_temperature_initial_layer\]\s*\nG92 E0\s*\nG1 E50 F200",
        "M104 S[nozzle_temperature_initial_layer]\nG92 E0\nG1 E25 F240 ; FAST_START concise purge",
        gc,
        count=1,
    )
    if (n1 + n2) > 0 and "; FAST_START_APPLIED" not in gc:
        gc = "; FAST_START_APPLIED\n" + gc
    return gc


def apply_low_poop_start_gcode(start_gcode: str) -> str:
    """
    Reduces the stock 100mm double startup poop purge (E50 + E50) to a single 30mm purge (E30),
    while keeping M109 S250, homing, nozzle wipe, ABL, and mech mode fast check intact.
    """
    gc = str(start_gcode or "")
    gc, n1 = re.subn(
        r"G92 E0\s*\nG1 E50 F200\s*\nM400\s*\nM104 S\[nozzle_temperature_initial_layer\]\s*\nG92 E0\s*\nG1 E50 F200",
        "M104 S[nozzle_temperature_initial_layer]\nG92 E0\nG1 E30 F240 ; LOW_POOP_START concise 30mm purge (vs 100mm stock)",
        gc,
        count=1,
    )
    if n1 > 0 and "; LOW_POOP_START_APPLIED" not in gc:
        gc = "; LOW_POOP_START_APPLIED\n" + gc
    return gc


def apply_post_print_venting(end_gcode: str, vent_seconds: int, fan_pct: int = 70) -> str:
    """Appends post-print chamber exhaust venting after heaters shut off."""
    sec = max(10, min(1800, int(vent_seconds)))
    pwm = int(round(max(20, min(100, int(fan_pct))) * 255 / 100))
    gc = str(end_gcode or "").rstrip()
    vent_block = (
        f"\n; POST_PRINT_VENT_APPLIED seconds={sec} fan_pct={fan_pct}\n"
        f"M106 P3 S{pwm} ; vent chamber fumes after print\n"
        f"G4 S{sec} ; chamber vent hold\n"
        f"M106 P3 S0 ; stop chamber exhaust fan\n"
    )
    return gc + "\n" + vent_block


def load_filament_profile(preset_name: str, strict: bool = True) -> dict:
    query = (preset_name or "black_petg_hf_calibrated").lower().replace("-", "_").replace("+", "_plus").replace(" ", "_")
    mapped = PROFILE_ALIASES.get(query, query)
    override = PROFILES_DIR if PROFILES_DIR != _CANONICAL_PROFILES_DIR else None
    avail = discover_filament_profiles(override_dir=override)

    # Exact stem, preset_id, or JSON alias match via shared precedence resolver (user overrides win! R4)
    for key in (mapped, query):
        hit = avail.get(key)
        if hit is not None and hit.exists():
            return json.loads(hit.read_text(encoding="utf-8"))

    # Fallback substring match on unique profile stems in precedence order
    seen_stems: set[str] = set()
    for pdir in _profile_dirs_to_scan():
        for p in sorted(pdir.glob("*.json")):
            stem = p.stem.lower()
            if stem in seen_stems or "base_config" in stem or "spools" in stem or "print_history" in stem:
                continue
            seen_stems.add(stem)
            if mapped in stem or query in stem:
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except Exception:
                    continue

    if strict:
        available = ", ".join(discover_material_choices())
        raise ValueError(f"Unknown filament profile '{preset_name}'. Available: {available}")

    fallback = PROFILES_DIR / "black_petg_hf_calibrated.json"
    if not fallback.exists():
        fallback = PROFILES_DIR / "bambu_petg_basic.json"
    return json.loads(fallback.read_text(encoding="utf-8"))


def _infer_material_family(raw_material: str, fallback_name: str = "") -> str:
    txt = f"{raw_material} {fallback_name}".upper()
    for fam in ("PETG", "ASA", "ABS", "TPU", "PA", "PC", "PLA"):
        if fam in txt:
            return fam
    return "PLA"


def _build_filament_start_gcode(
    filament_name: str,
    mat_type: str,
    exhaust_pct: int | float,
    pa_k: str,
    inject_m900: bool,
    nz_key: str,
    nozzle_mat: str,
) -> str:
    """
    Generates clean material-aware filament start G-code.
    NEVER inherits PLA's 'bed > 55 -> M106 P3 S200' (78% exhaust) onto PETG or quiet prints!
    """
    exh_clamped = max(0, min(100, int(round(float(exhaust_pct)))))
    exh_pwm = int(round(exh_clamped * 255 / 100.0))
    lines = [
        "; filament start gcode",
        f"M106 P3 S{exh_pwm} ; Calibrated {mat_type} chamber exhaust ({exh_clamped}%)",
    ]
    if mat_type == "PLA":
        lines.append("M142 P1 R35 S40 ; PLA chamber thermal protection")
    if inject_m900:
        lines.append(f"M900 K{pa_k} ; Calibrated {filament_name} PA ({nz_key}mm {nozzle_mat})")
    return "\n".join(lines)


def _resolve_filament_meta(
    material_name: str,
    nozzle_mm: float,
    ams_info: dict = None,
    base_filament_start_gcode: str = "; filament start gcode",
    printer: str = "p1s",
    chamber_temp_override: int = None,
) -> dict:
    """Computes schema-ready scalar strings for one filament slot (P1S or X2D)."""
    printer_key = normalize_printer_key(printer)
    is_x2d = printer_key == "x2d"
    filament = load_filament_profile(material_name)
    temps = filament.get("temperatures", {})
    ext_cfg = filament.get("extrusion", {})
    cool_cfg = filament.get("cooling", {})
    vol_cfg = filament.get("volumetric_limits", {})
    vol_speed = str(
        vol_cfg.get("max_volumetric_speed_x2d_mm3_s", vol_cfg.get("max_volumetric_speed_standard_mm3_s", 22.0))
        if is_x2d
        else vol_cfg.get("max_volumetric_speed_standard_mm3_s", 22.0)
    )

    mat_type = _infer_material_family(filament.get("material", ""), material_name)
    is_petg = mat_type == "PETG"
    nz_val = float(nozzle_mm)
    nz_key = f"{nz_val:.1f}"
    is_02 = abs(nz_val - 0.2) < 0.05
    is_06 = abs(nz_val - 0.6) < 0.05
    is_08 = abs(nz_val - 0.8) < 0.05
    nz_cfg = filament.get("nozzles", {}).get(nz_key, {})

    if ams_info and ams_info.get("color_hex") not in (None, "None", ""):
        color_hex = str(ams_info["color_hex"])
    else:
        color_hex = str(filament.get("color_hex", "#000000" if is_petg else "#6FCAEF"))

    nozzle_init = str(nz_cfg.get("nozzle_first_layer", temps.get("nozzle_first_layer", 240 if is_petg else 220)))
    nozzle_other = str(nz_cfg.get("nozzle_other_layers", temps.get("nozzle_other_layers", 240 if is_petg else 220)))
    nozzle_range = temps.get("nozzle_range") or ([230, 260] if is_petg else [190, 240])
    nz_range_low = str(min(int(nozzle_range[0]), int(float(nozzle_init)), int(float(nozzle_other))))
    nz_range_high = str(max(int(nozzle_range[1]), int(float(nozzle_init)), int(float(nozzle_other)), 260 if is_petg else 240))
    bed_temp = str(nz_cfg.get("bed_temp", temps.get("bed_textured_pei", 75 if is_petg else 55)))
    flow_ratio = str(nz_cfg.get("flow_ratio", ext_cfg.get("flow_ratio", 0.96 if is_petg else 0.98)))
    density_str = str(filament.get("density_g_cm3", 1.28 if is_petg else 1.24))
    if is_x2d and "max_volumetric_speed_x2d_mm3_s" in nz_cfg:
        vol_speed = str(nz_cfg["max_volumetric_speed_x2d_mm3_s"])
    elif "max_volumetric_speed_mm3_s" in nz_cfg:
        vol_speed = str(nz_cfg["max_volumetric_speed_mm3_s"])
    elif is_02 and is_petg:
        vol_speed = "1.8"
    else:
        vol_speed = str(vol_speed)

    # Enforce target printer hardware thermal & volumetric limits after all profile overrides (M15)
    spec_limits = get_printer_spec(printer_key)
    max_bed_c = float(spec_limits.get("max_bed_temp_c", 100))
    max_noz_c = float(spec_limits.get("max_nozzle_temp_c", 300))
    max_flow_s = float(spec_limits.get("max_flow_mm3_s", 22.0))
    for lbl, raw_v, lo, hi in (
        ("bed_temp", bed_temp, 0.0, max_bed_c),
        ("nozzle_first_layer", nozzle_init, 150.0, max_noz_c),
        ("nozzle_other_layers", nozzle_other, 150.0, max_noz_c),
        ("flow_ratio", flow_ratio, 0.5, 1.5),
        ("max_volumetric_speed", vol_speed, 0.5, max_flow_s),
    ):
        try:
            fv = float(raw_v)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Non-numeric filament setting '{lbl}'={raw_v!r} in profile '{material_name}'.") from exc
        if not math.isfinite(fv) or fv < lo or fv > hi:
            raise ValueError(
                f"Filament setting '{lbl}'={fv} in profile '{material_name}' exceeds "
                f"{spec_limits['display_name']} allowed range [{lo}, {hi}]."
            )

    if "pressure_advance_k" in nz_cfg:
        default_pa = nz_cfg["pressure_advance_k"]
    elif is_02:
        default_pa = ext_cfg.get("pressure_advance_k_02mm", 0.055 if is_petg else 0.040)
    elif is_06:
        default_pa = ext_cfg.get("pressure_advance_k_06mm", 0.024)
    elif is_08:
        default_pa = ext_cfg.get("pressure_advance_k_08mm", 0.018 if is_petg else 0.014)
    else:
        default_pa = ext_cfg.get("pressure_advance_k_04mm", ext_cfg.get("pressure_advance_k", 0.035 if is_petg else 0.020))

    if ams_info and ams_info.get("k_calibrated") and float(ams_info.get("k_factor", 0)) > 0:
        pa_k = str(ams_info["k_factor"])
    else:
        pa_k = str(default_pa)

    if is_x2d:
        fil_id, fil_code = resolve_system_filament_id("x2d", mat_type, nz_val)
    elif "filament_settings_id" in nz_cfg:
        fil_id = str(nz_cfg["filament_settings_id"])
        fil_code = str(nz_cfg.get("filament_id_code", "GFG02" if is_petg else "GFA00"))
    else:
        fil_id, fil_code = resolve_system_filament_id("p1s", mat_type, nz_val)

    retract_len = str(nz_cfg.get("retraction_length_mm", ext_cfg.get("retraction_length_06mm", 0.6) if (is_06 and is_petg) else ext_cfg.get("retraction_length_mm", 0.8)))
    retract_spd = str(int(round(float(nz_cfg.get("retraction_speed_mm_s", ext_cfg.get("retraction_speed_06mm", ext_cfg.get("retraction_speed_mm_s", 35)) if (is_06 and is_petg) else ext_cfg.get("retraction_speed_mm_s", 35))))))
    raw_deretract = nz_cfg.get("deretraction_speed_mm_s", ext_cfg.get("deretraction_speed_mm_s"))
    deretract_spd = str(int(round(float(raw_deretract)))) if raw_deretract is not None else "nil"
    raw_wipe = nz_cfg.get("wipe", ext_cfg.get("wipe"))
    wipe_flag = str(int(bool(raw_wipe))) if raw_wipe is not None else "nil"
    raw_wipe_dist = nz_cfg.get("wipe_distance_mm", ext_cfg.get("wipe_distance_mm"))
    wipe_dist = str(raw_wipe_dist) if raw_wipe_dist is not None else "nil"
    raw_rbw = nz_cfg.get("retract_before_wipe", ext_cfg.get("retract_before_wipe"))
    retract_before_wipe = str(raw_rbw) if raw_rbw is not None else None

    zhop_mm = str(nz_cfg.get("z_hop_mm", ext_cfg.get("z_hop_06mm", 0.25) if (is_06 and is_petg) else ext_cfg.get("z_hop_mm", 0.4)))
    raw_zhop_fil = str(nz_cfg.get("z_hop_type", ext_cfg.get("z_hop_type_06mm", "Slope Lift") if (is_06 and is_petg) else ext_cfg.get("z_hop_type", "Spiral Lift")))
    zhop_fil_type = {
        "Spiral": "Spiral Lift",
        "Normal": "Normal Lift",
        "Slope": "Slope Lift",
        "Auto": "Auto Lift",
    }.get(raw_zhop_fil, raw_zhop_fil)

    exhaust_fan = str(nz_cfg.get("exhaust_fan_speed", cool_cfg.get("exhaust_fan_speed", 40 if is_petg else 70)))
    nozzle_mat = str(nz_cfg.get("nozzle_material", "stainless_steel" if is_02 else "hardened_steel"))
    inject_m900 = bool(ext_cfg.get("inject_m900_start_gcode", is_petg))
    if is_x2d:
        start_gcode = "; filament start gcode\n"
    else:
        start_gcode = _build_filament_start_gcode(
            filament_name=filament["name"],
            mat_type=mat_type,
            exhaust_pct=float(exhaust_fan),
            pa_k=pa_k,
            inject_m900=inject_m900,
            nz_key=nz_key,
            nozzle_mat=nozzle_mat,
        )

    default_ch = int(nz_cfg.get("chamber_temp_x2d", temps.get("chamber_temp_x2d", 65 if mat_type in ("ABS", "ASA", "PA", "PC") else 0)))
    if chamber_temp_override is not None:
        chamber_temp_c = max(0, min(65, int(chamber_temp_override))) if is_x2d else 0
    else:
        chamber_temp_c = max(0, min(65, default_ch)) if is_x2d else 0

    fan_off_int = int(nz_cfg.get("fan_off_first_layers", cool_cfg.get("fan_off_first_layers", 1)))
    raw_full_fan = nz_cfg.get("full_fan_speed_layer", cool_cfg.get("full_fan_speed_layer"))
    if raw_full_fan is not None:
        full_fan_int = max(int(raw_full_fan), fan_off_int if is_petg else int(raw_full_fan))
    else:
        full_fan_int = (fan_off_int + 1) if is_petg else 0

    return {
        "filament": filament,
        "nz_cfg": nz_cfg,
        "nz_key": nz_key,
        "is_petg": is_petg,
        "fil_id": fil_id,
        "fil_code": fil_code,
        "mat_type": mat_type,
        "nozzle_material": nozzle_mat,
        "color_hex": color_hex,
        "density_str": density_str,
        "nozzle_init": nozzle_init,
        "nozzle_other": nozzle_other,
        "nozzle_range_low": nz_range_low,
        "nozzle_range_high": nz_range_high,
        "bed_temp": bed_temp,
        "chamber_temp": str(chamber_temp_c),
        "vol_speed": vol_speed,
        "flow_ratio": flow_ratio,
        "pa_k": pa_k,
        "retract_len": retract_len,
        "retract_spd": retract_spd,
        "bowden_retract_len": str(ext_cfg.get("bowden_retraction_length_mm", 2.0)),
        "bowden_retract_spd": str(int(round(float(ext_cfg.get("bowden_retraction_speed_mm_s", 25))))),
        "deretract_spd": deretract_spd,
        "wipe_flag": wipe_flag,
        "wipe_dist": wipe_dist,
        "retract_before_wipe": retract_before_wipe,
        "zhop_mm": zhop_mm,
        "zhop_fil_type": zhop_fil_type,
        "fan_min": str(nz_cfg.get("fan_min_speed", cool_cfg.get("part_fan_min", 25 if is_petg else 100))),
        "fan_max": str(nz_cfg.get("fan_max_speed", cool_cfg.get("part_fan_max_06mm", 55) if (is_06 and is_petg) else cool_cfg.get("part_fan_max", 45 if is_petg else 100))),
        "fan_off_layers": str(fan_off_int),
        "full_fan_layer": str(full_fan_int),
        "retract_min_travel": str(nz_cfg.get("retraction_minimum_travel_mm", ext_cfg.get("retraction_minimum_travel_mm", 1.0))),
        "slow_min_speed": str(nz_cfg.get("slow_down_min_speed", cool_cfg.get("slow_down_min_speed", 15 if is_petg else 20))),
        "aux_fan": str(nz_cfg.get("auxiliary_fan_speed", cool_cfg.get("auxiliary_fan_speed", 0 if is_petg else 60))),
        "exhaust_fan": exhaust_fan,
        "slow_layer_s": str(nz_cfg.get("slow_down_layer_time_s", cool_cfg.get("slow_down_layer_time_06mm_s", 6) if (is_06 and is_petg) else cool_cfg.get("slow_down_layer_time_s", 8 if is_petg else 4))),
        "overhang_fan": str(nz_cfg.get("overhang_fan_speed", cool_cfg.get("overhang_fan_speed", 100))),
        "overhang_thresh": str(nz_cfg.get("overhang_fan_threshold", cool_cfg.get("overhang_fan_threshold", "10%" if is_petg else "50%"))),
        "start_gcode": start_gcode,
        "end_gcode": str(nz_cfg.get("filament_end_gcode", ext_cfg.get("filament_end_gcode", "; filament end gcode \n\n"))),
        "temp_vitrif": "100" if mat_type in ("ABS", "ASA", "PC") else ("70" if is_petg else "45"),
        "cooling_slowdown_logic": str(nz_cfg.get("cooling_slowdown_logic", cool_cfg.get("cooling_slowdown_logic", "uniform_cooling"))),
        "cooling_transition_dist": str(nz_cfg.get("cooling_perimeter_transition_distance", cool_cfg.get("cooling_perimeter_transition_distance", 10))),
        "dry_temp": str(filament.get("drying_recommended", {}).get("temp_c", 65 if is_petg else 50)),
        "dry_hours": str(filament.get("drying_recommended", {}).get("hours", 6 if is_petg else 4)),
        "dry_cool_temp": str(filament.get("drying_recommended", {}).get("cooling_temp_c", 45 if is_petg else 40)),
    }


def _expand_filament_arrays(
    cfg: dict,
    slot_metas: list[dict],
    fil_diff: set,
    ams_eco: bool = False,
    scarf_type: str = "none",
    cooling_logic: str = "auto",
    ams_slot_numbers: list[int] = None,
    printer: str = "p1s",
    dual_support_interface: bool = False,
):
    """
    Populates per-filament list[str] entries for N >= 1 slots while preserving Bambu C++ schema.
    Supports both single-nozzle P1S (750 mm^3 incompatible flush) and dual-nozzle X2D
    (independent Direct Drive Nozzle 1 + Rear Bowden Nozzle 2 => 0 mm^3 cross-nozzle flush!).
    """
    printer_key = normalize_printer_key(printer)
    is_x2d = printer_key == "x2d"
    n = len(slot_metas)
    per_slot_keys = {
        "filament_settings_id": [m["fil_id"] for m in slot_metas],
        "default_filament_profile": [m["fil_id"] for m in slot_metas],
        "filament_type": [m["mat_type"] for m in slot_metas],
        "filament_vendor": ["Bambu Lab"] * n,
        "filament_ids": [m["fil_code"] for m in slot_metas],
        "filament_density": [m["density_str"] for m in slot_metas],
        "extruder_colour": [m["color_hex"] for m in slot_metas],
        "filament_colors": [m["color_hex"] for m in slot_metas],
        "filament_colour": [m["color_hex"] for m in slot_metas],
        "filament_multi_colour": [m["color_hex"] for m in slot_metas],
        "temperature_vitrification": [m["temp_vitrif"] for m in slot_metas],
        "nozzle_temperature_initial_layer": [m["nozzle_init"] for m in slot_metas],
        "nozzle_temperature": [m["nozzle_other"] for m in slot_metas],
        "nozzle_temperature_range_low": [m["nozzle_range_low"] for m in slot_metas],
        "nozzle_temperature_range_high": [m["nozzle_range_high"] for m in slot_metas],
        "textured_plate_temp": [m["bed_temp"] for m in slot_metas],
        "textured_plate_temp_initial_layer": [m["bed_temp"] for m in slot_metas],
        "hot_plate_temp": [m["bed_temp"] for m in slot_metas],
        "hot_plate_temp_initial_layer": [m["bed_temp"] for m in slot_metas],
        "filament_max_volumetric_speed": [m["vol_speed"] for m in slot_metas],
        "filament_flow_ratio": [m["flow_ratio"] for m in slot_metas],
        "enable_pressure_advance": ["1"] * n,
        "pressure_advance": [m["pa_k"] for m in slot_metas],
        "filament_retraction_length": [m["retract_len"] for m in slot_metas],
        "filament_retraction_speed": [m["retract_spd"] for m in slot_metas],
        "filament_deretraction_speed": [m["deretract_spd"] for m in slot_metas],
        "filament_wipe": [m["wipe_flag"] for m in slot_metas],
        "filament_wipe_distance": [m["wipe_dist"] for m in slot_metas],
        "filament_z_hop": [m["zhop_mm"] for m in slot_metas],
        "filament_z_hop_types": [m["zhop_fil_type"] for m in slot_metas],
        "fan_min_speed": [m["fan_min"] for m in slot_metas],
        "fan_max_speed": [m["fan_max"] for m in slot_metas],
        "close_fan_the_first_x_layers": [m["fan_off_layers"] for m in slot_metas],
        "full_fan_speed_layer": [m["full_fan_layer"] for m in slot_metas],
        "first_x_layer_fan_speed": ["0"] * n,
        "filament_retraction_minimum_travel": [m["retract_min_travel"] for m in slot_metas],
        "slow_down_min_speed": [m["slow_min_speed"] for m in slot_metas],
        "additional_cooling_fan_speed": [m["aux_fan"] for m in slot_metas],
        "during_print_exhaust_fan_speed": [m["exhaust_fan"] for m in slot_metas],
        "slow_down_layer_time": [m["slow_layer_s"] for m in slot_metas],
        "overhang_fan_speed": [m["overhang_fan"] for m in slot_metas],
        "overhang_fan_threshold": [m["overhang_thresh"] for m in slot_metas],
        "filament_start_gcode": [m["start_gcode"] for m in slot_metas],
        "filament_end_gcode": [m["end_gcode"] for m in slot_metas],
        "cooling_slowdown_logic": [
            cooling_logic if cooling_logic != "auto" else m["cooling_slowdown_logic"]
            for m in slot_metas
        ],
        "cooling_perimeter_transition_distance": [m["cooling_transition_dist"] for m in slot_metas],
        "filament_dev_ams_drying_temperature": [m["dry_temp"] for m in slot_metas],
        "filament_dev_ams_drying_time": [m["dry_hours"] for m in slot_metas],
        "filament_dev_drying_cooling_temperature": [m["dry_cool_temp"] for m in slot_metas],
        "filament_dev_drying_softening_temperature": [m["temp_vitrif"] for m in slot_metas],
    }

    if is_x2d:
        per_slot_keys["chamber_temperatures"] = [str(m.get("chamber_temp", "0")) for m in slot_metas]
        per_slot_keys["filament_diameter_map"] = [str(m.get("nz_key", "0.4")) for m in slot_metas]
        if any(int(float(m.get("chamber_temp", 0))) > 0 for m in slot_metas):
            fil_diff.add("chamber_temperatures")

    if any(m.get("retract_before_wipe") is not None for m in slot_metas):
        per_slot_keys["filament_retract_before_wipe"] = [
            str(m["retract_before_wipe"]) if m.get("retract_before_wipe") is not None else "nil"
            for m in slot_metas
        ]

    if scarf_type and scarf_type not in ("none", "off"):
        bs_scarf = SCARF_SEAM_MAP.get(str(scarf_type), str(scarf_type))
        per_slot_keys["filament_scarf_seam_type"] = [bs_scarf] * n

    if ams_eco:
        cfg["long_retractions_when_cut"] = ["1"] * max(1, len(cfg.get("long_retractions_when_cut", ["0", "0"])))
        cfg["retraction_distances_when_cut"] = ["14"] * max(1, len(cfg.get("retraction_distances_when_cut", ["18", "18"])))
        per_slot_keys["filament_long_retractions_when_cut"] = ["1"] * n
        per_slot_keys["filament_retraction_distances_when_cut"] = ["14"] * n

    tracked_fil_keys = {
        "nozzle_temperature_initial_layer",
        "nozzle_temperature",
        "nozzle_temperature_range_low",
        "nozzle_temperature_range_high",
        "textured_plate_temp",
        "textured_plate_temp_initial_layer",
        "hot_plate_temp",
        "hot_plate_temp_initial_layer",
        "filament_max_volumetric_speed",
        "filament_flow_ratio",
        "enable_pressure_advance",
        "pressure_advance",
        "filament_retraction_length",
        "filament_retraction_speed",
        "filament_deretraction_speed",
        "filament_wipe",
        "filament_wipe_distance",
        "filament_retract_before_wipe",
        "filament_z_hop",
        "filament_z_hop_types",
        "fan_min_speed",
        "fan_max_speed",
        "close_fan_the_first_x_layers",
        "full_fan_speed_layer",
        "first_x_layer_fan_speed",
        "filament_retraction_minimum_travel",
        "slow_down_min_speed",
        "additional_cooling_fan_speed",
        "during_print_exhaust_fan_speed",
        "slow_down_layer_time",
        "overhang_fan_speed",
        "overhang_fan_threshold",
        "filament_start_gcode",
        "filament_end_gcode",
        "cooling_slowdown_logic",
        "cooling_perimeter_transition_distance",
        "filament_dev_ams_drying_temperature",
        "filament_dev_ams_drying_time",
        "filament_dev_drying_cooling_temperature",
        "filament_dev_drying_softening_temperature",
        "filament_scarf_seam_type",
        "filament_long_retractions_when_cut",
        "filament_retraction_distances_when_cut",
    }

    for k, vals in per_slot_keys.items():
        cfg[k] = [str(v) for v in vals]
        if k in tracked_fil_keys:
            fil_diff.add(k)

    # Normalize untouched base filament_* arrays cleanly for N >= 1 (fixes 2-variant Standard/High-Flow leak at N=2!)
    explicit_keys = set(per_slot_keys.keys())
    if n > 1:
        cfg["filament_colour_type"] = ["1"] * n
        cfg["filament_is_support"] = ["0"] * n
        cfg["filament_soluble"] = ["0"] * n
        if ams_slot_numbers and len(ams_slot_numbers) >= n:
            cfg["filament_map"] = [str(int(ams_slot_numbers[i])) for i in range(n)]
        else:
            cfg["filament_map"] = [str(i + 1) for i in range(n)]
        cfg["filament_self_index"] = [str(i + 1) for i in range(n)]
        cfg["filament_printable"] = ["3"] * n
        cfg["filament_diameter"] = ["1.75"] * n
        cfg["filament_minimal_purge_on_wipe_tower"] = ["15"] * n
        cfg["filament_prime_volume"] = ["45"] * n
        cfg["filament_volume_map"] = [str(i) for i in range(n)]
        if is_x2d:
            if dual_support_interface or (n == 2 and slot_metas[0]["mat_type"] != slot_metas[1]["mat_type"]):
                cfg["filament_nozzle_map"] = ["1", "2"] + ["1"] * max(0, n - 2)
            else:
                cfg["filament_nozzle_map"] = ["1"] * n
        else:
            cfg["filament_nozzle_map"] = ["0"] * n
        cfg["filament_cost"] = ["24.99"] * n
        cfg["activate_air_filtration"] = ["0"] * n
        cfg["complete_print_exhaust_fan_speed"] = [m["exhaust_fan"] for m in slot_metas]
        cfg["cool_plate_temp"] = ["35"] * n
        cfg["cool_plate_temp_initial_layer"] = ["35"] * n
        cfg["eng_plate_temp"] = ["0"] * n
        cfg["eng_plate_temp_initial_layer"] = ["0"] * n
        cfg["supertack_plate_temp"] = ["45"] * n
        cfg["supertack_plate_temp_initial_layer"] = ["45"] * n
        cfg["fan_cooling_layer_time"] = ["100"] * n
        cfg["slow_down_for_layer_cooling"] = ["1"] * n
        explicit_keys.update({
            "filament_colour_type",
            "filament_is_support",
            "filament_soluble",
            "filament_map",
            "filament_self_index",
            "filament_printable",
            "filament_diameter",
            "filament_minimal_purge_on_wipe_tower",
            "filament_prime_volume",
            "filament_volume_map",
            "filament_nozzle_map",
            "filament_cost",
        })
        for k, v in list(cfg.items()):
            if k.startswith("filament_") and k not in explicit_keys and isinstance(v, list) and len(v) in (1, 2):
                cfg[k] = [v[0]] * n
        for fk in (
            "additional_fan_full_speed_layer",
            "chamber_temperatures",
            "close_additional_fan_first_x_layers",
            "close_optional_fan_first_x_layers",
            "counter_coef_1",
            "counter_coef_2",
            "counter_coef_3",
            "counter_limit_max",
            "counter_limit_min",
            "default_filament_colour",
            "effect_plate_temp",
            "effect_plate_temp_initial_layer",
            "enable_overhang_bridge_fan",
            "fins_extrude_safe_temp",
            "first_x_layer_optional_fan_speed",
            "first_x_layer_part_fan_speed",
            "hole_coef_1",
            "hole_coef_2",
            "hole_coef_3",
            "hole_limit_max",
            "hole_limit_min",
            "impact_strength_z",
            "ironing_fan_speed",
            "long_retractions_when_ec",
            "min_temperature_when_ec",
            "no_slow_down_for_cooling_on_outwalls",
            "optional_cooling_fan_speed",
            "optional_fan_full_speed_layer",
            "overhang_threshold_participating_cooling",
            "override_process_overhang_speed",
            "pre_start_fan_time",
            "reduce_fan_stop_start_freq",
            "required_nozzle_HRC",
            "retraction_distances_when_ec",
            "volumetric_speed_coefficients",
        ):
            if fk not in explicit_keys and isinstance(cfg.get(fk), list) and len(cfg[fk]) in (1, 2):
                cfg[fk] = [cfg[fk][0]] * n
        same_family = len({m["mat_type"] for m in slot_metas}) == 1
        x2d_independent_dual = is_x2d and n == 2 and cfg.get("filament_nozzle_map") == ["1", "2"]
        if x2d_independent_dual:
            cfg["flush_volumes_vector"] = ["0"] * (2 * n)
            cfg["flush_multiplier"] = ["1"]
            cfg["flush_volumes_matrix"] = ["0"] * (n * n)
        else:
            cfg["flush_volumes_vector"] = (["140"] if same_family else ["750"]) * (2 * n)
            cfg["flush_multiplier"] = ["0.65" if (ams_eco and same_family) else "1"]
            matrix = []
            for i in range(n):
                lum_i = _hex_luminance(slot_metas[i]["color_hex"])
                for j in range(n):
                    if i == j:
                        matrix.append("0")
                    elif slot_metas[i]["mat_type"] != slot_metas[j]["mat_type"]:
                        matrix.append("750")
                    else:
                        lum_j = _hex_luminance(slot_metas[j]["color_hex"])
                        delta = lum_j - lum_i
                        if delta > 0:
                            vol = int(round(260 + 200 * delta))
                        else:
                            vol = int(round(220 + 80 * delta))
                        matrix.append(str(max(140, min(460, vol))))
            cfg["flush_volumes_matrix"] = matrix
    else:
        if ams_slot_numbers:
            cfg["filament_map"] = [str(int(ams_slot_numbers[0]))]
        if is_x2d:
            cfg["filament_nozzle_map"] = ["1"]
        for k, v in list(cfg.items()):
            if k.startswith("filament_") and k not in explicit_keys and isinstance(v, list) and len(v) == 2:
                cfg[k] = [v[0]]


def rewrite_3mf_project_settings(
    src_3mf: Path,
    dst_3mf: Path,
    new_cfg: dict,
    plater_name: str = None,
    object_extruders: list[int] = None,
    part_extruders: list[int] = None,
    custom_gcode_xml: bytes = None,
):
    """Safely rewrites Metadata/project_settings.config, sanitized plater_name, optional object/part extruders & custom_gcode_per_layer.xml."""
    tmp_zip = dst_3mf.with_name(f"{dst_3mf.stem}.{os.getpid()}.rewrite.tmp.zip")
    cfg_bytes = json.dumps(new_cfg, indent=4, ensure_ascii=False).encode("utf-8")
    clean_label = sanitize_bambu_name(plater_name)[:42] if plater_name else None
    try:
        with zipfile.ZipFile(src_3mf, "r") as zin, zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            found = False
            found_custom_xml = False
            for item in zin.infolist():
                if item.filename == "Metadata/project_settings.config":
                    zout.writestr(item.filename, cfg_bytes)
                    found = True
                elif item.filename == "Metadata/custom_gcode_per_layer.xml" and custom_gcode_xml is not None:
                    zout.writestr(item.filename, custom_gcode_xml)
                    found_custom_xml = True
                elif item.filename == "Metadata/model_settings.config" and (clean_label or object_extruders or part_extruders):
                    ms_root = ET.fromstring(zin.read(item.filename))
                    if clean_label:
                        for pl in ms_root.findall("plate"):
                            updated = False
                            for md in pl.findall("metadata"):
                                if md.attrib.get("key") == "plater_name":
                                    md.attrib["value"] = clean_label
                                    updated = True
                                    break
                            if not updated:
                                ET.SubElement(pl, "metadata", key="plater_name", value=clean_label)
                    if object_extruders:
                        objs = ms_root.findall("object")
                        for idx_obj, obj_el in enumerate(objs):
                            ext_val = str(object_extruders[min(idx_obj, len(object_extruders) - 1)])
                            updated_e = False
                            for md in obj_el.findall("metadata"):
                                if md.attrib.get("key") == "extruder":
                                    md.attrib["value"] = ext_val
                                    updated_e = True
                                    break
                            if not updated_e:
                                ET.SubElement(obj_el, "metadata", key="extruder", value=ext_val)
                    if part_extruders:
                        p_idx = 0
                        for obj_el in ms_root.findall("object"):
                            for part_el in obj_el.findall("part"):
                                ext_val = str(part_extruders[min(p_idx, len(part_extruders) - 1)])
                                updated_pe = False
                                for md in part_el.findall("metadata"):
                                    if md.attrib.get("key") == "extruder":
                                        md.attrib["value"] = ext_val
                                        updated_pe = True
                                        break
                                if not updated_pe:
                                    ET.SubElement(part_el, "metadata", key="extruder", value=ext_val)
                                p_idx += 1
                    zout.writestr(item.filename, ET.tostring(ms_root, encoding="utf-8", xml_declaration=True))
                else:
                    zout.writestr(item.filename, zin.read(item.filename))
            if not found:
                zout.writestr("Metadata/project_settings.config", cfg_bytes)
            if custom_gcode_xml is not None and not found_custom_xml:
                zout.writestr("Metadata/custom_gcode_per_layer.xml", custom_gcode_xml)
        os.replace(tmp_zip, dst_3mf)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise


def _parse_expected_3mf_plate_ids(project_3mf: Path) -> tuple[list[int], list[str]]:
    """
    Reads declared plate IDs from Metadata/model_settings.config inside a .3mf (V04).
    Returns (unique_sorted_ids, metadata_errors). Rejects malformed/duplicate/missing IDs explicitly.
    """
    try:
        with zipfile.ZipFile(project_3mf, "r") as zf:
            names = set(zf.namelist())
            if "Metadata/model_settings.config" not in names:
                return [], ["3MF missing Metadata/model_settings.config; cannot establish declared plate IDs"]
            root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            plates = root.findall("plate")
            if not plates:
                return [], ["Metadata/model_settings.config declares zero <plate> elements"]
            raw_ids: list[int] = []
            for idx_p, pl in enumerate(plates, start=1):
                found_id = None
                for md in pl.findall("metadata"):
                    if md.attrib.get("key") == "plater_id":
                        raw_v = str(md.attrib.get("value", "")).strip()
                        if re.fullmatch(r"[1-9]\d*", raw_v):
                            found_id = int(raw_v)
                        else:
                            return [], [f"Invalid plater_id {raw_v!r} on plate #{idx_p} in model_settings.config"]
                        break
                if found_id is None:
                    return [], [f"Missing plater_id on plate #{idx_p} in model_settings.config"]
                raw_ids.append(found_id)
            if len(raw_ids) != len(set(raw_ids)):
                return [], [f"Duplicate plater_id values in model_settings.config: {raw_ids}"]
            return sorted(raw_ids), []
    except zipfile.BadZipFile:
        return [], [f"Invalid 3MF ZIP archive: {project_3mf.name}"]
    except Exception as exc:
        return [], [f"Failed to parse plate metadata in {project_3mf.name}: {exc}"]


def _parse_orca_duration_seconds(raw_txt: str) -> float:
    total = 0.0
    for val, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", raw_txt.lower()):
        v = float(val)
        if unit == "d":
            total += v * 86400.0
        elif unit == "h":
            total += v * 3600.0
        elif unit == "m":
            total += v * 60.0
        elif unit == "s":
            total += v
    return total


def _parse_orca_gcode_metrics(gcode_files: list[Path], expect_z_contouring: bool = False) -> dict:
    """Extracts weight, time, layer height, walls, infill, and effective ZAA setting from OrcaSlicer G-code."""
    used_g = 0.0
    pred_sec = 0.0
    lh = 0.0
    walls = 0
    infill_pct = 0.0
    zaa_values: list[str] = []
    per_plate_zaa: dict[str, str | None] = {}
    for gf in gcode_files:
        txt = gf.read_text(encoding="utf-8", errors="replace")
        m_g = re.search(r";\s*filament used \[g\]\s*=\s*([^\r\n]+)", txt, re.IGNORECASE)
        if m_g:
            for num in re.findall(r"[0-9]+(?:\.[0-9]+)?", m_g.group(1)):
                used_g += float(num)
        m_t = re.search(r";\s*estimated printing time \(normal mode\)\s*=\s*([^\r\n]+)", txt, re.IGNORECASE)
        if not m_t:
            m_t = re.search(r";\s*total estimated time:\s*([^\r\n;]+)", txt, re.IGNORECASE)
        if not m_t:
            m_t = re.search(r";\s*model printing time:\s*([^\r\n;]+)", txt, re.IGNORECASE)
        if m_t:
            pred_sec += _parse_orca_duration_seconds(m_t.group(1))
        if lh == 0.0:
            m_lh = re.search(r";\s*layer_height\s*=\s*([0-9.]+)", txt, re.IGNORECASE)
            if m_lh:
                lh = float(m_lh.group(1))
        if walls == 0:
            m_w = re.search(r";\s*wall_loops\s*=\s*(\d+)", txt, re.IGNORECASE)
            if m_w:
                walls = int(m_w.group(1))
        if infill_pct == 0.0:
            m_inf = re.search(r";\s*sparse_infill_density\s*=\s*([0-9.]+)", txt, re.IGNORECASE)
            if m_inf:
                infill_pct = float(m_inf.group(1))
        m_zaa = re.search(r";\s*(?:zaa_enabled|z_contouring)\s*=\s*([^\r\n]+)", txt, re.IGNORECASE)
        if m_zaa:
            val_z = m_zaa.group(1).strip()
            zaa_values.append(val_z)
            per_plate_zaa[gf.name] = val_z
        else:
            per_plate_zaa[gf.name] = None
    zaa_failed_plates = [
        pname for pname, val in per_plate_zaa.items()
        if val is None or val.lower() not in ("1", "true", "yes")
    ]
    return {
        "used_g": used_g,
        "pred_sec": pred_sec,
        "layer_height": lh,
        "wall_loops": walls,
        "infill_pct": infill_pct,
        "zaa_values": zaa_values,
        "per_plate_zaa": per_plate_zaa,
        "zaa_failed_plates": zaa_failed_plates,
        "zaa_effective": bool(per_plate_zaa) and len(zaa_failed_plates) == 0,
        "expect_z_contouring": expect_z_contouring,
    }


def verify_slice_with_bambu_cli(
    project_3mf: Path,
    is_petg: bool = False,
    slicer_exe: Path = None,
    max_exhaust_pct: int | None = None,
    printer: str = "p1s",
    expect_z_contouring: bool = False,
) -> dict:
    """
    Runs real headless Bambu Studio or OrcaSlicer slicing (--slice 0) into an auto-cleaned temp folder,
    enforces a 1:1 bijection between expected plates and non-empty plate_*.gcode files, checks
    return_code == 0, ZERO warnings across ALL plates, runs gcode_inspector.py on EVERY plate,
    and returns verified=False whenever warnings, missing plates, or G-code audit failures occur.
    """
    exe = Path(slicer_exe) if slicer_exe else BAMBU_STUDIO_PATH
    if not exe.exists():
        return {"verified": False, "reason": f"Slicer executable not found: {exe}"}
    is_orca = "orca" in exe.name.lower()

    with tempfile.TemporaryDirectory() as td:
        cmd = [str(exe), "--slice", "0", "--outputdir", td, str(project_3mf)]
        rc_proc, _stdout, stderr, timed_out = _run_slicer_cmd(cmd, timeout=90)
        if timed_out:
            return {"verified": False, "reason": f"{exe.name} --slice 0 timed out after 90s"}
        rj_path = Path(td) / "result.json"
        gcode_files = sorted(Path(td).glob("*.gcode"), key=lambda p: p.name)
        strict_plate_re = re.compile(r"^plate_([1-9]\d*)\.gcode$")
        gcode_by_plate: dict[int, Path] = {}
        file_plate_ids: list[int] = []
        file_integrity_errors: list[str] = []
        for gf in gcode_files:
            m_pid = strict_plate_re.fullmatch(gf.name)
            if not m_pid:
                file_integrity_errors.append(
                    f"unrecognized or non-canonical G-code filename '{gf.name}' (expected exact 'plate_<N>.gcode')"
                )
                continue
            pid_f = int(m_pid.group(1))
            if pid_f in gcode_by_plate:
                file_integrity_errors.append(f"duplicate G-code file for plate {pid_f}: '{gf.name}'")
                continue
            gcode_by_plate[pid_f] = gf
            file_plate_ids.append(pid_f)
        gcode_exists = len(gcode_files) > 0

        warn_parts: list[str] = []
        used_g = 0.0
        pred_sec = 0.0
        bridge_s = 0.0
        overhang_s = 0.0
        sliced_lh = 0.0
        sliced_walls = 0
        sliced_infill = 0.0
        project_plate_ids, project_meta_errors = _parse_expected_3mf_plate_ids(project_3mf)
        expected_plate_ids: list[int] = list(project_plate_ids)
        plate_integrity_errors: list[str] = list(project_meta_errors) + list(file_integrity_errors)
        plates_sliced = 0

        if rj_path.exists():
            if rc_proc != 0:
                partial_files = sorted(p.name for p in Path(td).iterdir())
                return {
                    "verified": False,
                    "return_code": rc_proc,
                    "exit_code_hex": f"0x{(int(rc_proc) & 0xFFFFFFFF):08X}",
                    "partial_artifacts": partial_files,
                    "command": cmd,
                    "reason": _format_slicer_failure(exe.name, rc_proc, _stdout, stderr, partial_files),
                }
            data = json.loads(rj_path.read_text(encoding="utf-8"))
            rc = data.get("return_code", -1)
            plates = data.get("sliced_plates", [])
            if rc != 0 or not plates:
                return {
                    "verified": False,
                    "return_code": rc,
                    "reason": data.get("error_string", "Unknown slicer error"),
                }
            plates_sliced = len(plates)
            sliced_lh = round(float(data.get("layer_height", 0.0)), 3)
            sliced_walls = int(data.get("wall_loops", 0))
            sliced_infill = round(float(data.get("sparse_infill_density", 0.0)), 1)
            def _parse_strict_plate_int(val):
                if isinstance(val, bool):
                    return None
                if isinstance(val, int):
                    return val if val > 0 else None
                if isinstance(val, str):
                    s = val.strip()
                    if re.fullmatch(r"[1-9]\d*", s):
                        return int(s)
                return None

            reported_ids: list[int] = []
            for idx_p, pl in enumerate(plates, start=1):
                # Native Bambu Studio 2.9.2 writes 'id' (1-based); also accept legacy 'index' separately,
                # rejecting non-integral values (e.g. 1.8, True) and conflicting id vs index (V04/R6).
                has_id = "id" in pl and pl.get("id") is not None
                has_index = "index" in pl and pl.get("index") is not None
                if not has_id and not has_index:
                    plate_integrity_errors.append(f"plate record #{idx_p} in result.json missing 'id'/'index'")
                    continue
                pid_id = _parse_strict_plate_int(pl.get("id")) if has_id else None
                pid_index = _parse_strict_plate_int(pl.get("index")) if has_index else None
                if has_id and pid_id is None:
                    plate_integrity_errors.append(f"invalid plate 'id' {pl.get('id')!r} in result.json")
                    continue
                if has_index and pid_index is None:
                    plate_integrity_errors.append(f"invalid plate 'index' {pl.get('index')!r} in result.json")
                    continue
                if has_id and has_index and pid_id != pid_index:
                    plate_integrity_errors.append(
                        f"conflicting plate 'id'={pid_id} and 'index'={pid_index} in result.json"
                    )
                    continue
                pid = pid_id if pid_id is not None else pid_index
                reported_ids.append(pid)
                wm = (pl.get("warning_message") or "").strip()
                if wm:
                    warn_parts.append(f"Plate {pid}: {wm}" if len(plates) > 1 else wm)
                for f in pl.get("filaments", []):
                    used_g += float(f.get("total_used_g", 0.0))
                pred_sec += float(
                    pl.get("total_predication")
                    or pl.get("total_prediction")
                    or pl.get("main_predication")
                    or 0.0
                )
                ft = pl.get("feature_type_times", {})
                bridge_s += float(ft.get("Bridge", 0.0))
                overhang_s += float(ft.get("Overhang wall", 0.0))

            # Exact 3-way identity equality: project_plate_ids == reported_ids == file_plate_ids (H11/V04)!
            if len(reported_ids) != len(set(reported_ids)):
                plate_integrity_errors.append(f"duplicate plate indices in result.json: {reported_ids}")
            if not project_meta_errors:
                missing_in_report = sorted(set(project_plate_ids) - set(reported_ids))
                extra_in_report = sorted(set(reported_ids) - set(project_plate_ids))
                if missing_in_report:
                    plate_integrity_errors.append(
                        f"project plate(s) omitted from slicer result.json: {missing_in_report}"
                    )
                if extra_in_report:
                    plate_integrity_errors.append(
                        f"undeclared extra plate(s) in slicer result.json: {extra_in_report} (project declares {project_plate_ids})"
                    )
        elif is_orca and rc_proc == 0 and gcode_exists:
            # OrcaSlicer 2.5+ writes plate_*.gcode directly without Bambu's result.json
            plates_sliced = len(gcode_by_plate)
            om = _parse_orca_gcode_metrics(
                [gcode_by_plate[pid] for pid in sorted(gcode_by_plate)],
                expect_z_contouring=expect_z_contouring,
            )
            used_g = om["used_g"]
            pred_sec = om["pred_sec"]
            sliced_lh = round(float(om["layer_height"]), 3)
            sliced_walls = int(om["wall_loops"])
            sliced_infill = round(float(om["infill_pct"]), 1)
            # Surface Orca stderr setting-substitution warnings explicitly
            for sln in stderr.splitlines():
                s_clean = sln.strip()
                if s_clean.lower().startswith("warning:"):
                    warn_parts.append(s_clean)
            if expect_z_contouring and not om["zaa_effective"]:
                warn_parts.append(
                    f"OrcaSlicer did not activate Z-contouring on plate(s) {om['zaa_failed_plates']} "
                    f"(per_plate_zaa={om['per_plate_zaa']})."
                )
        else:
            partial_files = sorted(p.name for p in Path(td).iterdir())
            return {
                "verified": False,
                "return_code": rc_proc,
                "exit_code_hex": f"0x{(int(rc_proc) & 0xFFFFFFFF):08X}",
                "partial_artifacts": partial_files,
                "command": cmd,
                "reason": _format_slicer_failure(exe.name, rc_proc, _stdout, stderr, partial_files),
            }

        # Strict exact filename/plate matching (never falls back to unnamed file count! V04)
        missing_plates: list[str] = list(plate_integrity_errors)
        ordered_targets: list[Path] = []
        for pid in expected_plate_ids:
            gf = gcode_by_plate.get(pid)
            if gf is None or gf.stat().st_size == 0:
                missing_plates.append(f"plate_{pid}.gcode")
            else:
                ordered_targets.append(gf)
        extra_file_pids = sorted(set(file_plate_ids) - set(expected_plate_ids))
        if extra_file_pids:
            missing_plates.append(f"unexpected extra plate G-code file(s): {extra_file_pids}")

        warn_msg = " | ".join(warn_parts)

        gcode_audit = None
        plate_audits = []
        failing_plate_reasons: list[str] = []
        audit_ok = (len(missing_plates) == 0) and (len(ordered_targets) > 0)
        for gf in ordered_targets:
            try:
                ga = inspect_gcode(str(gf), is_petg=is_petg, printer=printer)
                plate_audits.append(ga)
                if not ga.get("passed_gcode_audit", False):
                    audit_ok = False
                    p_iss = "; ".join(str(x) for x in (ga.get("issues") or ["G-code audit failed"]))
                    failing_plate_reasons.append(f"{gf.name}: {p_iss}")
            except Exception as ex:
                plate_audits.append({"file": gf.name, "error": str(ex), "passed_gcode_audit": False})
                audit_ok = False
                failing_plate_reasons.append(f"{gf.name}: {ex}")
        if plate_audits:
            gcode_audit = plate_audits[0]

        verified = bool(gcode_exists and not missing_plates and not warn_msg and audit_ok)
        reason = None
        if not verified:
            if missing_plates:
                reason = f"Incomplete slice output (missing/mismatched G-code): {', '.join(missing_plates)}"
            elif warn_msg:
                reason = f"Slicer warning: {warn_msg}"
            elif failing_plate_reasons:
                reason = f"G-code audit failed: {' | '.join(failing_plate_reasons)}"
            else:
                reason = "No G-code file generated"

        return {
            "verified": verified,
            "reason": reason,
            "slicer": exe.name,
            "gcode_generated": gcode_exists,
            "plates_sliced": plates_sliced,
            "expected_plates": expected_plate_ids,
            "missing_plates": missing_plates,
            "warning_message": warn_msg,
            "sliced_layer_height": sliced_lh,
            "sliced_wall_loops": sliced_walls,
            "sliced_infill_pct": sliced_infill,
            "exact_weight_g": round(used_g, 2),
            "exact_time_min": round(pred_sec / 60.0, 1),
            "bridge_time_s": round(bridge_s, 1),
            "overhang_wall_time_s": round(overhang_s, 1),
            "gcode_audit": gcode_audit,
            "plate_audits": plate_audits,
        }


def build_bambu_project(
    input_files,
    output_filename: str = None,
    material_name: str = "black_petg_hf_calibrated",
    nozzle_mm: float = 0.4,
    mode: str = "auto",
    user_prompt: str = None,
    quality: str = None,
    enable_auto_orient: bool = True,
    supports_policy: str = "auto",
    dual_support_interface: bool = False,
    interface_material: str = None,
    ams_slot: int = None,
    ams_slots: list[int] = None,
    print_sequence: str = "by-layer",
    lock_z_axis: bool = False,
    verify_slice: bool = True,
    allow_plugged_cavity: bool = False,
    pause_at_z: list[float] = None,
    color_swaps: list[tuple[float, int]] = None,
    scarf_seam: str = "off",
    ironing: str = "off",
    fuzzy_skin: str = "none",
    fuzzy_dist: float = 0.8,
    fuzzy_thick: float = 0.3,
    fuzzy_noise: str = "classic",
    fuzzy_scale: float = 1.0,
    fuzzy_octaves: int = 4,
    fuzzy_persistence: float = 0.5,
    ams_eco: bool = True,
    brick_layers: bool = False,
    palette_colors: list[str] = None,
    assemble_parts: bool = False,
    part_extruders: list[int] = None,
    fast_start: bool = False,
    low_poop_start: bool = True,
    quiet_mode: bool = False,
    vent_after_sec: int = 0,
    support_ironing: bool = None,
    counterbore_bridging: str = None,
    cooling_logic: str = "auto",
    alternate_extra_wall: bool = None,
    seam_away_overhangs: bool = None,
    embed_wall_infill: bool = None,
    slicer: str = "bambu",
    z_contouring: bool = False,
    printer: str = None,
    chamber_temp: int = None,
) -> dict:
    printer_key = normalize_printer_key(printer)
    printer_spec = get_printer_spec(printer_key)
    is_x2d = printer_key == "x2d"
    dual_zone = bool(dual_support_interface and printer_spec.get("dual_physical_nozzles"))

    if isinstance(input_files, (str, Path)):
        in_paths = [Path(input_files).resolve()]
    else:
        in_paths = [Path(f).resolve() for f in input_files]

    for p in in_paths:
        if not p.exists():
            raise FileNotFoundError(f"Input file not found: {p}")

    if dual_support_interface and color_swaps:
        if any(int(slot) == 2 for _, slot in color_swaps):
            raise ValueError(
                "Invalid combination: --dual reserves Slot 2 for breakaway support interface, "
                "which conflicts with --color-swap targeting Slot 2."
            )

    slicer_key = str(slicer or "bambu").strip().lower()
    if slicer_key == "orca":
        slicer_exe = ORCA_SLICER_PATH
        if not slicer_exe.exists():
            raise FileNotFoundError(f"OrcaSlicer executable not found at {slicer_exe} (set ORCA_SLICER_EXE in .env)")
    else:
        slicer_exe = BAMBU_STUDIO_PATH

    primary_in = in_paths[0]
    model_name = primary_in.stem
    if output_filename is None:
        output_filename = f"{model_name}.3mf"
    elif not str(output_filename).lower().endswith(".3mf"):
        output_filename = f"{output_filename}.3mf"

    out_req = Path(output_filename)
    if out_req.is_absolute():
        out_3mf = out_req.resolve()
        work_out_dir = out_3mf.parent
        renders_dir = work_out_dir / "renders"
        qa_identity = out_3mf.stem
    else:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        # Strip leading 'output/' if caller passed a repo-relative path like 'output/foo.3mf'
        rel_out = Path(*out_req.parts[1:]) if (len(out_req.parts) >= 2 and out_req.parts[0].lower() == "output") else out_req
        out_3mf = (OUTPUT_DIR / rel_out).resolve()
        work_out_dir = out_3mf.parent
        # Preserve relative subfolders under OUTPUT_DIR/renders so Unicode/Cyrillic and
        # space-vs-underscore folder names NEVER collide (V06/R3), while top-level outputs
        # stay directly at output/renders/<name>_QA_SHEET.png.
        try:
            rel_under_out = out_3mf.relative_to(OUTPUT_DIR.resolve())
        except ValueError:
            renders_dir = work_out_dir / "renders"
        else:
            rel_parent = rel_under_out.parent
            renders_dir = (
                (OUTPUT_DIR / "renders" / rel_parent).resolve()
                if rel_parent != Path(".")
                else (OUTPUT_DIR / "renders")
            )
        qa_identity = out_3mf.stem
    work_out_dir.mkdir(parents=True, exist_ok=True)
    model_name = out_3mf.stem

    base_p1s_cfg = load_base_printer_config(printer_key)
    if not base_p1s_cfg:
        raise RuntimeError(f"Base {printer_spec['display_name']} config missing or empty: {get_base_config_path(printer_key)}")

    print("\n=======================================================")
    print(f"[*] MASTER SLICER ({slicer_exe.name} | {printer_spec['display_name']}): '{output_filename}'")
    print("=======================================================")

    # 1. DFM & Cavity Audit + Smooth Tessellation (<=245k faces) + Cavity-Safe Surgical Healing
    # Use a unique sibling staging directory so existing good output .3mf is NEVER deleted on failure (M06)!
    staging_dir = Path(tempfile.mkdtemp(prefix=f".stage_{model_name}_", dir=str(work_out_dir)))
    prepared_inputs = []
    temp_files = []
    stage1_3mf = staging_dir / f"{model_name}_stage1.3mf"
    staged_out_3mf = staging_dir / f"{model_name}_staged.3mf"
    primary_dfm = None
    primary_mesh = None
    all_meshes = []
    all_dfms = []
    slice_verification = {"verified": False}
    release_passed = False
    qa_res = {"sheet_path": None}
    weight_g = 0.0
    est_mins = 0.0
    orient_info = {}
    filament = None
    primary_meta = None
    proc_id = ""
    slicing_plan = {}
    is_petg = False

    try:
        for idx, p in enumerate(in_paths):
            is_step = p.suffix.lower() in [".step", ".stp"]
            audit_target = p
            if is_step:
                from build123d import import_step, export_stl
                from OCP.BRepTools import BRepTools
                import trimesh as _tm
                shape = import_step(str(p))
                tmp_stl = staging_dir / f"{p.stem}_brep_{idx}_temp.stl"
                for lin_tol, ang_tol in ((0.002, 0.025), (0.005, 0.045), (0.012, 0.10)):
                    BRepTools.Clean_s(shape.wrapped)
                    export_stl(shape, str(tmp_stl), tolerance=lin_tol, angular_tolerance=ang_tol)
                    if len(_tm.load(str(tmp_stl), force="mesh").faces) <= 245000:
                        break
                audit_target = tmp_stl
                temp_files.append(tmp_stl)

            dfm_rep, m_obj = run_dfm_audit(
                str(audit_target),
                nozzle_mm=nozzle_mm,
                printer=printer_key,
                dual_nozzle=dual_zone,
                allow_multi_shell=bool(assemble_parts),
            )
            if idx == 0:
                primary_dfm = dfm_rep
                primary_mesh = m_obj

            if dfm_rep["cavities"]["plugged_cavity_detected"] and not allow_plugged_cavity:
                raise RuntimeError(
                    f"BLOCKED BY DFM AUDIT: Plugged internal cavity detected in '{p.name}' at Z={dfm_rep['cavities']['plugged_z_ranges_mm']} mm! "
                    "Fix boolean order ('Keep-Out Cavity Subtracted Last') or pass --allow-plugged if intentional."
                )

            work_path = audit_target if is_step else p
            needs_heal = (
                not is_step
                and (
                    not dfm_rep["is_watertight"]
                    or dfm_rep["topology"]["overlapping_unmerged_shells"]
                    or (not assemble_parts and dfm_rep["topology"]["shell_count"] > 1)
                )
            )
            if needs_heal:
                print(f"[*] Healing mesh topology safely via Surgical Heal (cavity-preserving): {p.name}")
                from blender_mesh_tools import surgical_heal
                healed_tmp = staging_dir / f"{p.stem}_healed_{idx}_temp.stl"
                surgical_heal(str(p), str(healed_tmp), ground_z0=not assemble_parts)
                work_path = healed_tmp
                temp_files.append(healed_tmp)
                dfm_rep, m_obj = run_dfm_audit(
                    str(work_path),
                    nozzle_mm=nozzle_mm,
                    printer=printer_key,
                    dual_nozzle=dual_zone,
                    allow_multi_shell=bool(assemble_parts),
                )
                if idx == 0:
                    primary_dfm = dfm_rep
                    primary_mesh = m_obj

            all_dfms.append(dfm_rep)
            all_meshes.append(m_obj)
            prepared_inputs.append((work_path, is_step))

        def _aggregate_dfm(dfms: list[dict]) -> dict:
            if len(dfms) <= 1:
                return dfms[0]
            agg = json.loads(json.dumps(dfms[0]))
            agg["overhangs"]["needs_external_supports"] = any(
                d.get("overhangs", {}).get("needs_external_supports", False) for d in dfms
            )
            agg["overhangs"]["external_overhang_area_mm2"] = round(
                sum(float(d.get("overhangs", {}).get("external_overhang_area_mm2", 0.0)) for d in dfms), 2
            )
            agg["overhangs"]["internal_ceiling_area_mm2"] = round(
                sum(float(d.get("overhangs", {}).get("internal_ceiling_area_mm2", 0.0)) for d in dfms), 2
            )
            agg["cavities"]["has_internal_cavity"] = any(
                d.get("cavities", {}).get("has_internal_cavity", False) for d in dfms
            )
            agg["needs_brim"] = any(d.get("needs_brim", False) for d in dfms)
            return agg

        def _apply_plan_overrides(plan: dict, nz_val_in: float) -> dict:
            max_lh = 0.14 if abs(nz_val_in - 0.2) < 0.05 else (0.42 if abs(nz_val_in - 0.6) < 0.05 else (0.56 if abs(nz_val_in - 0.8) < 0.05 else 0.28))
            if quality:
                q_val = min(float(quality), max_lh)
                plan["layer_height"] = f"{q_val:.2f}"
                raw_init = 0.10 if abs(nz_val_in - 0.2) < 0.05 else (0.16 if q_val <= 0.10 else (0.30 if nz_val_in > 0.5 else 0.20))
                plan["initial_layer_height"] = f"{min(raw_init, max_lh):.2f}"
            if supports_policy == "on" or dual_support_interface:
                plan["enable_support"] = 1
                if not agg_dfm["cavities"]["has_internal_cavity"] and plan.get("mode_key") == "AESTHETIC_HQ":
                    plan["support_on_build_plate_only"] = 0
            elif supports_policy == "off":
                plan["enable_support"] = 0
            return plan

        agg_dfm = _aggregate_dfm(all_dfms)

        # 2. Resolve Engineering Mode & Calibrated Parameters
        if mode == "auto" and user_prompt:
            mode_key, detected_mat, _ = analyze_user_prompt(user_prompt)
            if material_name in ("black_petg_hf_calibrated", "bambu_petg_basic") and detected_mat:
                material_name = detected_mat
        elif mode.upper() in ENGINEERING_MODES:
            mode_key = mode.upper()
        elif mode.lower() in ["aesthetic", "hq", "figure"]:
            mode_key = "AESTHETIC_HQ"
        elif mode.lower() in ["mechanical", "strength", "power"]:
            mode_key = "MECHANICAL_STRENGTH"
        elif mode.lower() in ["precision", "fit", "threads"]:
            mode_key = "PRECISION_FIT"
        elif mode.lower() in ["draft", "fast"]:
            mode_key = "FAST_DRAFT"
        else:
            mode_key = "PRECISION_FIT" if agg_dfm["cavities"]["has_internal_cavity"] else "MECHANICAL_STRENGTH"

        # Query Live AMS Slots BEFORE resolving filaments if --ams-slot or --ams-slots is provided
        requested_slots = ams_slots if ams_slots else ([ams_slot] if ams_slot else [])
        ams_slot_map = {}
        if requested_slots:
            try:
                from bambu_p1s_client import BambuP1SClient
                client = BambuP1SClient(printer=printer_key)
                summary = client.get_formatted_summary()
                for s in summary.get("ams_slots", []):
                    if s.get("slot") in requested_slots:
                        ams_slot_map[int(s["slot"])] = s
                        print(
                            f"[*] Live AMS Slot {s['slot']} synced: {s['material']} "
                            f"({s['color_hex']}, Hum={summary.get('ams_humidity')}/5 {summary.get('ams_humidity_grade')})"
                        )
                for w in summary.get("warnings", []):
                    print(f"    [!] AMS Telemetry Warning: {w}")
            except Exception as ex:
                print(f"[!] Note: Live AMS telemetry unreachable ({ex}); using local profile '{material_name}'.")

        ledger_path = get_ledger_path(printer_key)
        primary_ams = ams_slot_map.get(requested_slots[0]) if requested_slots else None
        primary_ledger = spool_ledger.get_slot(requested_slots[0], path=ledger_path) if (spool_ledger and requested_slots) else None
        if material_name == "auto":
            if primary_ledger and primary_ledger.get("profile"):
                material_name = primary_ledger["profile"]
                print(f"[*] Spool Ledger Auto-Profile (Slot {requested_slots[0]}): '{material_name}'")
            elif primary_ams and "PLA" in primary_ams["material"].upper():
                material_name = "bambu_pla_basic"
            else:
                material_name = "petg_rapid_black_bs29_v2"
        elif primary_ams:
            if "PETG" in primary_ams["material"].upper() and "pla" in material_name.lower():
                material_name = primary_ledger["profile"] if (primary_ledger and "petg" in str(primary_ledger.get("profile", "")).lower()) else "petg_rapid_black_bs29_v2"
            elif "PLA" in primary_ams["material"].upper() and "petg" in material_name.lower():
                material_name = primary_ledger["profile"] if (primary_ledger and "pla" in str(primary_ledger.get("profile", "")).lower()) else "bambu_pla_basic"

        slicing_plan = _apply_plan_overrides(
            resolve_slicing_parameters(mode_key, material_name, primary_mesh, agg_dfm, nozzle_mm=nozzle_mm),
            float(nozzle_mm),
        )

        # 3. Smart Auto-Orientation (Rigid assembly-preserving transform for assemble_parts=True! H08)
        package_inputs = []
        orient_info = {}
        orient_mode = "aesthetic" if mode_key == "AESTHETIC_HQ" else "mechanical"
        oriented_dfms = []
        oriented_meshes = []
        expected_assembly_extents = None

        if assemble_parts and len(prepared_inputs) > 1:
            import numpy as _np
            import trimesh as _tm
            from auto_orienter import find_optimal_orientation

            if enable_auto_orient:
                # Compute ONE rigid transform for the entire assembly so relative offsets & Z stack stay exact!
                combined_m = _tm.util.concatenate([m.copy() for m in all_meshes])
                o_res = find_optimal_orientation(
                    combined_m, mode=orient_mode, lock_z_axis=lock_z_axis, printer=printer_key, dual_nozzle=dual_zone
                )
                rot_mat = o_res["matrix"]
                comb_rot = combined_m.copy()
                comb_rot.apply_transform(rot_mat)
                c_min = comb_rot.bounds[0]
                c_max = comb_rot.bounds[1]
                shift_vec = _np.array([-(c_min[0] + c_max[0]) * 0.5, -(c_min[1] + c_max[1]) * 0.5, -c_min[2]])
                orient_info = {k: v for k, v in o_res.items() if k != "mesh"}
                for idx, ((wp, _is_step), orig_m) in enumerate(zip(prepared_inputs, all_meshes)):
                    part_m = orig_m.copy()
                    part_m.apply_transform(rot_mat)
                    part_m.apply_translation(shift_vec)
                    tmp_or = staging_dir / f"{wp.stem}_rigid_{idx}_temp.stl"
                    part_m.export(str(tmp_or))
                    temp_files.append(tmp_or)
                    package_inputs.append(str(tmp_or))
                    o_dfm, o_mesh = run_dfm_audit(
                        str(tmp_or), nozzle_mm=nozzle_mm, printer=printer_key, dual_nozzle=dual_zone, allow_multi_shell=True
                    )
                    oriented_dfms.append(o_dfm)
                    oriented_meshes.append(o_mesh)
            else:
                for idx, (wp, _is_step) in enumerate(prepared_inputs):
                    package_inputs.append(str(wp))
                    oriented_dfms.append(all_dfms[idx])
                    oriented_meshes.append(all_meshes[idx])

            comb_final = _tm.util.concatenate([m.copy() for m in oriented_meshes])
            expected_assembly_extents = [float(x) for x in comb_final.extents]
            primary_mesh = comb_final
            primary_dfm = oriented_dfms[0]
        else:
            for idx, (wp, _is_step) in enumerate(prepared_inputs):
                if enable_auto_orient:
                    tmp_or = staging_dir / f"{wp.stem}_orient_{idx}_temp.stl"
                    _, o_res = auto_orient_and_save(
                        str(wp), str(tmp_or), mode=orient_mode, lock_z_axis=lock_z_axis, printer=printer_key, dual_nozzle=dual_zone
                    )
                    temp_files.append(tmp_or)
                    package_inputs.append(str(tmp_or))
                    o_dfm, o_mesh = run_dfm_audit(
                        str(tmp_or),
                        nozzle_mm=nozzle_mm,
                        printer=printer_key,
                        dual_nozzle=dual_zone,
                        allow_multi_shell=bool(assemble_parts),
                    )
                    oriented_dfms.append(o_dfm)
                    oriented_meshes.append(o_mesh)
                    if idx == 0:
                        orient_info = {k: v for k, v in o_res.items() if k != "mesh"}
                        primary_dfm, primary_mesh = o_dfm, o_mesh
                else:
                    package_inputs.append(str(wp))
                    oriented_dfms.append(all_dfms[idx])
                    oriented_meshes.append(all_meshes[idx])

        if enable_auto_orient and oriented_dfms:
            agg_dfm = _aggregate_dfm(oriented_dfms)
            slicing_plan = _apply_plan_overrides(
                resolve_slicing_parameters(mode_key, material_name, primary_mesh, agg_dfm, nozzle_mm=nozzle_mm),
                float(nozzle_mm),
            )

        # Final Geometry DFM Gate BEFORE publishing (H10: carry EVERY DFM failure forward!)
        geometry_issues: list[str] = []
        if assemble_parts and len(oriented_dfms) > 1:
            for idx_d, d_rep in enumerate(oriented_dfms, start=1):
                for iss in (d_rep.get("issues") or []):
                    low_iss = iss.lower()
                    # Only elevated per-part Z=0 grounding (and explicitly allowed plugged cavity) may be waived per sub-part
                    if "not grounded at z=0" in low_iss:
                        continue
                    if allow_plugged_cavity and "plugged cavity" in low_iss:
                        continue
                    geometry_issues.append(f"Part {idx_d} ({d_rep['file']}): {iss}")
            # Validate combined assembled bounds & grounding
            comb_min_z = float(primary_mesh.bounds[0][2])
            max_x_env, max_y_env, max_z_env = get_envelope(printer_key, dual_nozzle=dual_zone)
            if (
                primary_mesh.extents[0] > max_x_env + 0.1
                or primary_mesh.extents[1] > max_y_env + 0.1
                or primary_mesh.extents[2] > max_z_env + 0.1
            ):
                geometry_issues.append(
                    f"Assembled bounds {primary_mesh.extents.round(1).tolist()} exceed {printer_spec['display_name']} volume."
                )
            if abs(comb_min_z) > 0.25:
                geometry_issues.append(f"Assembled model is not grounded at Z=0 (Zmin={comb_min_z:.3f} mm).")
        else:
            for d_rep in oriented_dfms:
                eff_issues = [
                    iss for iss in (d_rep.get("issues") or [])
                    if not (allow_plugged_cavity and "PLUGGED CAVITY" in iss.upper())
                ]
                if eff_issues:
                    geometry_issues.extend(f"{d_rep['file']}: {iss}" for iss in eff_issues)

        # 4. Build Schema-Safe Calibrated P1S Config (Single or Multi-Slot AMS / Dual Breakaway)
        cfg = dict(base_p1s_cfg)
        proc_diff = set()
        fil_diff = set()
        mach_diff = set()

        base_fsg = cfg.get("filament_start_gcode", ["; filament start gcode"])
        base_fsg_str = base_fsg[0] if isinstance(base_fsg, list) and base_fsg else str(base_fsg)

        slot_metas = [
            _resolve_filament_meta(
                material_name, nozzle_mm, primary_ams, base_fsg_str,
                printer=printer_key, chamber_temp_override=chamber_temp,
            )
        ]
        object_extruders = None

        if dual_support_interface:
            iface_mat = interface_material or ("bambu_pla_basic" if slot_metas[0]["is_petg"] else "petg_rapid_black_bs29_v2")
            iface_ams = ams_slot_map.get(requested_slots[1]) if len(requested_slots) > 1 else None
            iface_meta = _resolve_filament_meta(
                iface_mat, nozzle_mm, iface_ams, base_fsg_str,
                printer=printer_key, chamber_temp_override=chamber_temp,
            )
            if slot_metas[0]["is_petg"]:
                iface_meta["aux_fan"] = "0"
                iface_meta["exhaust_fan"] = slot_metas[0]["exhaust_fan"]
                if not is_x2d:
                    iface_meta["start_gcode"] = _build_filament_start_gcode(
                        filament_name=iface_meta["filament"]["name"],
                        mat_type=iface_meta["mat_type"],
                        exhaust_pct=float(iface_meta["exhaust_fan"]),
                        pa_k=iface_meta["pa_k"],
                        inject_m900=False,
                        nz_key=f"{float(nozzle_mm):.1f}",
                        nozzle_mat=iface_meta["nozzle_material"],
                    )
            slot_metas.append(iface_meta)
            purge_lbl = "0 mm^3 dual-nozzle!" if is_x2d else "flush=750 mm^3"
            print(f"[*] Dual Breakaway Interface: Part={slot_metas[0]['mat_type']} (Slot 1) | Interface={slot_metas[1]['mat_type']} (Slot 2, {purge_lbl})")
        elif len(requested_slots) > 1:
            for s_idx in requested_slots[1:]:
                s_ams = ams_slot_map.get(s_idx)
                s_led = spool_ledger.get_slot(s_idx, path=ledger_path) if spool_ledger else None
                s_mat = material_name
                if s_led and s_led.get("profile"):
                    s_mat = s_led["profile"]
                elif s_ams:
                    if "PETG" in s_ams["material"].upper():
                        s_mat = "petg_rapid_black_bs29_v2"
                    elif "PLA" in s_ams["material"].upper():
                        s_mat = "bambu_pla_basic"
                slot_metas.append(
                    _resolve_filament_meta(
                        s_mat, nozzle_mm, s_ams, base_fsg_str,
                        printer=printer_key, chamber_temp_override=chamber_temp,
                    )
                )
            object_extruders = [min(i + 1, len(slot_metas)) for i in range(len(package_inputs))]

        max_swap_slot = max([int(s) for _, s in (color_swaps or [])] or [1])
        while len(slot_metas) < max_swap_slot:
            extra_meta = _resolve_filament_meta(
                material_name, nozzle_mm, None, base_fsg_str,
                printer=printer_key, chamber_temp_override=chamber_temp,
            )
            if palette_colors and len(slot_metas) < len(palette_colors):
                extra_meta["color_hex"] = palette_colors[len(slot_metas)]
            slot_metas.append(extra_meta)
        if palette_colors:
            for i_col, hex_c in enumerate(palette_colors):
                if i_col < len(slot_metas) and hex_c:
                    slot_metas[i_col]["color_hex"] = hex_c

        primary_meta = slot_metas[0]
        filament = primary_meta["filament"]
        nz_cfg = primary_meta.get("nz_cfg", {})
        ext_cfg = filament.get("extrusion", {})
        speeds_cfg = filament.get("speed_recommendations_mm_s", {})
        is_petg = primary_meta["is_petg"]
        nz_val = float(nozzle_mm)
        nz_key = f"{nz_val:.1f}"
        is_02 = abs(nz_val - 0.2) < 0.05
        is_06 = abs(nz_val - 0.6) < 0.05
        is_08 = abs(nz_val - 0.8) < 0.05

        # Honor explicit profile layer height / initial layer height / elephant foot when user didn't pass --quality
        requested_lh = slicing_plan["layer_height"]
        if not quality:
            if "layer_height_mm" in nz_cfg:
                slicing_plan["layer_height"] = f"{float(nz_cfg['layer_height_mm']):.2f}"
            if "initial_layer_height_mm" in nz_cfg:
                slicing_plan["initial_layer_height"] = f"{float(nz_cfg['initial_layer_height_mm']):.2f}"
        if "elefant_foot_compensation_mm" in nz_cfg:
            slicing_plan["elefant_foot_compensation"] = str(nz_cfg["elefant_foot_compensation_mm"])

        # Print resolved effective plan AFTER all profile overrides (L03)
        lh_note = (
            f"{slicing_plan['layer_height']} mm (profile override from {requested_lh} mm)"
            if slicing_plan["layer_height"] != requested_lh
            else f"{slicing_plan['layer_height']} mm"
        )
        print(f"[*] Engineering Mode:     {slicing_plan['mode_title']}")
        print(f"[*] Filament / Nozzle:    {material_name} | {nozzle_mm:.1f} mm nozzle")
        print(f"[*] Layer / Walls:        {lh_note} | {slicing_plan['wall_loops']} walls | {slicing_plan['infill_density']} {slicing_plan['infill_pattern']}")
        print(f"[*] Supports / Brim:      Supports={'ON' if slicing_plan['enable_support'] else 'OFF (Self-Supporting)'} | Brim={slicing_plan['brim_type']}")
        for note in slicing_plan["adaptive_notes"]:
            print(f"    - {note}")

        if geometry_issues:
            reason_dfm = "; ".join(geometry_issues)
            print(f"[X] BLOCKED BY FINAL DFM GATE: {reason_dfm}")
            return {
                "project_3mf": None,
                "release_passed": False,
                "printer": printer_key,
                "qa_sheet": None,
                "dfm_report": primary_dfm,
                "geometry_issues": geometry_issues,
                "slice_verification": {"verified": False, "reason": f"DFM gate failed: {reason_dfm}"},
                "plan": slicing_plan,
                "material": filament["name"],
                "nozzle_mm": nozzle_mm,
                "weight_g": 0.0,
                "time_min": 0.0,
                "orient_info": orient_info,
            }

        # Machine, Exclusion Zone & Arc Fitting (P1S or X2D)
        cfg["bed_exclude_area"] = list(printer_spec["bed_exclude_area"])
        set_bambu_cfg(cfg, "printer_model", printer_spec["printer_model"])
        set_bambu_cfg(cfg, "printer_structure", "corexy")
        set_bambu_cfg(cfg, "curr_bed_type", "Textured PEI Plate")
        set_bambu_cfg(cfg, "exclude_object", "1", proc_diff)
        set_bambu_cfg(cfg, "enable_arc_fitting", "0" if (brick_layers or z_contouring) else "1", proc_diff)
        set_bambu_cfg(cfg, "resolution", "0.012", proc_diff)

        # Nozzle material type (stainless_steel vs hardened_steel)
        nozzle_mat = primary_meta.get("nozzle_material", "stainless_steel" if is_02 else "hardened_steel")
        if not is_x2d and nozzle_mat in ("stainless_steel", "hardened_steel", "brass"):
            set_bambu_cfg(cfg, "nozzle_type", nozzle_mat, mach_diff)

        if print_sequence == "by-object":
            set_bambu_cfg(cfg, "print_sequence", "by object", proc_diff)
            max_z_all = max((float(m.extents[2]) for m in oriented_meshes if m is not None), default=0.0)
            x_rod_lim = float(printer_spec["x_rod_clearance_mm"])
            if len(package_inputs) > 1 and max_z_all > x_rod_lim:
                print(
                    f"    [!] Warning: print_sequence='by-object' with part height {max_z_all:.1f} mm "
                    f"(> {x_rod_lim:.1f} mm {printer_spec['display_name']} X-rod clearance) -- verify object spacing!"
                )
        else:
            set_bambu_cfg(cfg, "print_sequence", "by layer", proc_diff)

        if is_x2d:
            lh_val = float(slicing_plan["layer_height"])
            x2d_proc_04 = {
                0.08: "0.08mm High Quality @BBL X2D",
                0.12: "0.12mm High Quality @BBL X2D",
                0.16: "0.16mm Standard @BBL X2D",
                0.20: "0.20mm Standard @BBL X2D",
                0.24: "0.24mm Standard @BBL X2D",
            }
            if is_02 or is_06 or is_08:
                proc_id = printer_spec["default_process_by_nozzle"][nz_key]
            else:
                closest_lh = min(x2d_proc_04.keys(), key=lambda x: abs(x - lh_val))
                proc_id = x2d_proc_04[closest_lh]
            printer_id = f"Bambu Lab X2D {nz_key} nozzle"
            set_bambu_cfg(cfg, "printer_settings_id", printer_id)
            set_bambu_cfg(cfg, "printer_variant", nz_key)
            cfg["nozzle_diameter"] = [nz_key, nz_key]
            cfg["extruder_nozzle_diameter"] = [nz_key, nz_key]
            max_lh_str = str(nz_cfg.get("max_layer_height_mm", {"0.2": "0.14", "0.4": "0.28", "0.6": "0.42", "0.8": "0.56"}[nz_key]))
            min_lh_str = str(nz_cfg.get("min_layer_height_mm", {"0.2": "0.06", "0.4": "0.08", "0.6": "0.12", "0.8": "0.16"}[nz_key]))
            cfg["max_layer_height"] = [max_lh_str, max_lh_str]
            cfg["min_layer_height"] = [min_lh_str, min_lh_str]
            mach_diff.add("max_layer_height")
            mach_diff.add("min_layer_height")
            cfg["inherits_group"] = [proc_id] + [m["fil_id"] for m in slot_metas] + [printer_id]
            cfg["compatible_printers"] = [printer_id]
            cfg["print_compatible_printers"] = [printer_id]
            cfg["upward_compatible_machine"] = [
                f"Bambu Lab A1 {nz_key} nozzle",
                f"Bambu Lab P2S {nz_key} nozzle",
                f"Bambu Lab H2S {nz_key} nozzle",
                f"Bambu Lab H2D {nz_key} nozzle",
            ]
            dd_ret = primary_meta["retract_len"]
            bw_ret = primary_meta.get("bowden_retract_len", "2")
            cfg["retraction_length"] = [dd_ret, dd_ret, dd_ret, bw_ret, bw_ret, bw_ret]
            mach_diff.add("retraction_length")
            default_lw = {"0.2": "0.22", "0.4": "0.42", "0.6": "0.62", "0.8": "0.82"}[nz_key]
            lw_main = str(nz_cfg.get("line_width_mm", default_lw))
            for lw_key in [
                "line_width", "outer_wall_line_width", "inner_wall_line_width",
                "internal_solid_infill_line_width", "sparse_infill_line_width",
                "top_surface_line_width", "support_line_width",
                "skeleton_infill_line_width", "skin_infill_line_width",
            ]:
                set_bambu_cfg(cfg, lw_key, lw_main, proc_diff)
            set_bambu_cfg(cfg, "initial_layer_line_width", str(nz_cfg.get("initial_layer_line_width_mm", "0.50" if nz_key == "0.4" else lw_main)), proc_diff)
        elif is_02 or is_06 or is_08:
            default_proc = {"0.2": "0.10mm Standard @BBL X1C 0.2 nozzle", "0.6": "0.24mm Standard @BBL X1C 0.6 nozzle", "0.8": "0.32mm Standard @BBL X1C 0.8 nozzle"}[nz_key]
            proc_id = str(nz_cfg.get("process_settings_id", default_proc))
            printer_id = f"Bambu Lab P1S {nz_key} nozzle"
            set_bambu_cfg(cfg, "printer_settings_id", printer_id)
            set_bambu_cfg(cfg, "printer_variant", nz_key)
            set_bambu_cfg(cfg, "nozzle_diameter", nz_key)
            set_bambu_cfg(cfg, "retraction_length", "0.4" if is_02 else ("1.4" if is_06 else "0.8"), mach_diff)
            set_bambu_cfg(cfg, "max_layer_height", str(nz_cfg.get("max_layer_height_mm", "0.14" if is_02 else ("0.42" if is_06 else "0.56"))), mach_diff)
            set_bambu_cfg(cfg, "min_layer_height", str(nz_cfg.get("min_layer_height_mm", "0.06" if is_02 else ("0.12" if is_06 else "0.16"))), mach_diff)
            tmpl_path = P1S_START_GCODE_TEMPLATES.get(nz_key)
            if tmpl_path and tmpl_path.exists():
                s_gc = json.loads(tmpl_path.read_text(encoding="utf-8")).get("machine_start_gcode")
                if s_gc:
                    cfg["machine_start_gcode"] = str(s_gc)
            cfg["inherits_group"] = [proc_id] + [m["fil_id"] for m in slot_metas] + [printer_id]
            cfg["compatible_printers"] = [printer_id]
            cfg["print_compatible_printers"] = [
                f"Bambu Lab X1 Carbon {nz_key} nozzle",
                f"Bambu Lab X1 {nz_key} nozzle",
                printer_id,
                f"Bambu Lab X1E {nz_key} nozzle",
            ]
            cfg["upward_compatible_machine"] = [
                f"Bambu Lab P1P {nz_key} nozzle",
                f"Bambu Lab X1 {nz_key} nozzle",
                f"Bambu Lab X1 Carbon {nz_key} nozzle",
                f"Bambu Lab X1E {nz_key} nozzle",
            ]
            default_lw = {"0.2": "0.22", "0.6": "0.62", "0.8": "0.82"}[nz_key]
            lw_main = str(nz_cfg.get("line_width_mm", default_lw))
            for lw_key in [
                "line_width", "outer_wall_line_width", "inner_wall_line_width",
                "initial_layer_line_width", "internal_solid_infill_line_width",
                "sparse_infill_line_width", "top_surface_line_width", "support_line_width",
                "skeleton_infill_line_width", "skin_infill_line_width",
            ]:
                set_bambu_cfg(cfg, lw_key, lw_main, proc_diff)
            if "initial_layer_line_width_mm" in nz_cfg:
                set_bambu_cfg(cfg, "initial_layer_line_width", str(nz_cfg["initial_layer_line_width_mm"]), proc_diff)
            elif is_02:
                set_bambu_cfg(cfg, "initial_layer_line_width", "0.25", proc_diff)
            default_top_lw = {"0.2": "0.20", "0.6": "0.56", "0.8": "0.74"}[nz_key]
            set_bambu_cfg(cfg, "top_surface_line_width", str(nz_cfg.get("top_surface_line_width_mm", default_top_lw)), proc_diff)
            set_bambu_cfg(cfg, "top_shell_thickness", str(nz_cfg.get("top_shell_thickness_mm", "0.96" if not is_08 else "1.28")), proc_diff)
        else:
            lh_val = float(slicing_plan["layer_height"])
            if not quality and "process_settings_id" in nz_cfg:
                proc_id = str(nz_cfg["process_settings_id"])
            elif abs(lh_val - 0.08) < 0.01:
                proc_id = "0.08mm Extra Fine @BBL P1P"
            elif abs(lh_val - 0.12) < 0.01:
                proc_id = "0.12mm Fine @BBL P1P"
            elif abs(lh_val - 0.16) < 0.01:
                proc_id = "0.16mm Optimal @BBL P1P"
            elif abs(lh_val - 0.24) < 0.01:
                proc_id = "0.24mm Draft @BBL P1P"
            else:
                proc_id = "0.20mm Standard @BBL P1P"

            set_bambu_cfg(cfg, "printer_settings_id", "Bambu Lab P1S 0.4 nozzle")
            set_bambu_cfg(cfg, "printer_variant", "0.4")
            set_bambu_cfg(cfg, "nozzle_diameter", "0.4")
            cfg["inherits_group"] = [proc_id] + [m["fil_id"] for m in slot_metas] + ["Bambu Lab P1S 0.4 nozzle"]
            cfg["compatible_printers"] = ["Bambu Lab P1S 0.4 nozzle"]
            lw_04 = str(nz_cfg.get("line_width_mm", "0.42"))
            for lw_key in [
                "line_width", "outer_wall_line_width", "inner_wall_line_width",
                "internal_solid_infill_line_width", "sparse_infill_line_width",
                "top_surface_line_width", "support_line_width",
                "skeleton_infill_line_width", "skin_infill_line_width",
            ]:
                set_bambu_cfg(cfg, lw_key, lw_04, proc_diff)
            if "top_surface_line_width_mm" in nz_cfg:
                set_bambu_cfg(cfg, "top_surface_line_width", str(nz_cfg["top_surface_line_width_mm"]), proc_diff)
            set_bambu_cfg(cfg, "initial_layer_line_width", str(nz_cfg.get("initial_layer_line_width_mm", "0.50")), proc_diff)

        # First-layer speeds & initial_layer_flow_ratio (from nz_cfg OR speeds_cfg)
        first_spd = nz_cfg.get("first_layer_speed", speeds_cfg.get("first_layer"))
        first_inf_spd = nz_cfg.get("first_layer_infill_speed", speeds_cfg.get("first_layer_infill"))
        if first_spd is not None:
            set_bambu_cfg(cfg, "initial_layer_speed", str(first_spd), proc_diff)
        elif is_petg:
            set_bambu_cfg(cfg, "initial_layer_speed", "35", proc_diff)
        if first_inf_spd is not None:
            set_bambu_cfg(cfg, "initial_layer_infill_speed", str(first_inf_spd), proc_diff)
        elif is_petg:
            set_bambu_cfg(cfg, "initial_layer_infill_speed", "45", proc_diff)
        if "initial_layer_flow_ratio" in nz_cfg:
            set_bambu_cfg(cfg, "initial_layer_flow_ratio", str(nz_cfg["initial_layer_flow_ratio"]), proc_diff)

        # Profile-driven process/machine keys: NEVER poison PLA profiles with PETG-only fallbacks!
        if "top_surface_pattern" in nz_cfg or (is_petg and is_06):
            set_bambu_cfg(cfg, "top_surface_pattern", str(nz_cfg.get("top_surface_pattern", "monotonic")), proc_diff)
        if "infill_wall_overlap" in nz_cfg or (is_petg and is_06):
            set_bambu_cfg(cfg, "infill_wall_overlap", str(nz_cfg.get("infill_wall_overlap", "25%")), proc_diff)
        if "top_solid_infill_flow_ratio" in nz_cfg or (is_petg and is_06):
            set_bambu_cfg(cfg, "top_solid_infill_flow_ratio", str(nz_cfg.get("top_solid_infill_flow_ratio", "0.99" if is_06 else "0.97")), proc_diff)
        if "seam_gap" in nz_cfg or (is_petg and is_06):
            set_bambu_cfg(cfg, "seam_gap", str(nz_cfg.get("seam_gap", "10%")), proc_diff)

        # Machine extruder keys go to mach_diff (NOT proc_diff!)
        rbw = nz_cfg.get("retract_before_wipe", ext_cfg.get("retract_before_wipe"))
        if rbw is None and is_petg and is_06:
            rbw = "70%"
        if rbw is not None:
            set_bambu_cfg(cfg, "retract_before_wipe", str(rbw), mach_diff)

        deretract = nz_cfg.get("deretraction_speed_mm_s", ext_cfg.get("deretraction_speed_mm_s"))
        if deretract is not None:
            set_bambu_cfg(cfg, "deretraction_speed", str(int(round(float(deretract)))), mach_diff)

        wipe_d = nz_cfg.get("wipe_distance_mm", ext_cfg.get("wipe_distance_mm"))
        if wipe_d is not None:
            set_bambu_cfg(cfg, "wipe_distance", str(wipe_d), mach_diff)

        role_wipe = nz_cfg.get("role_base_wipe_speed", ext_cfg.get("role_base_wipe_speed"))
        if role_wipe is not None:
            set_bambu_cfg(cfg, "role_base_wipe_speed", str(int(bool(role_wipe))), proc_diff)
        wipe_spd = nz_cfg.get("wipe_speed", ext_cfg.get("wipe_speed"))
        if wipe_spd is not None:
            set_bambu_cfg(cfg, "wipe_speed", str(wipe_spd), proc_diff)
        detour = nz_cfg.get("max_travel_detour_distance", ext_cfg.get("max_travel_detour_distance"))
        if detour is not None:
            set_bambu_cfg(cfg, "max_travel_detour_distance", str(detour), proc_diff)

        if "small_perimeter_threshold_mm" in nz_cfg or (is_petg and is_06):
            sm_t = str(nz_cfg.get("small_perimeter_threshold_mm", "6.5"))
            sm_s = str(nz_cfg.get("small_perimeter_speed", "40%"))
            set_bambu_cfg(cfg, "small_perimeter_threshold", sm_t, proc_diff)
            set_bambu_cfg(cfg, "small_perimeter_speed", sm_s, proc_diff)
        if any(k in nz_cfg for k in ("overhang_2_4_speed", "overhang_3_4_speed", "overhang_4_4_speed")) or (is_petg and is_06):
            set_bambu_cfg(cfg, "overhang_2_4_speed", str(nz_cfg.get("overhang_2_4_speed", "30")), proc_diff)
            set_bambu_cfg(cfg, "overhang_3_4_speed", str(nz_cfg.get("overhang_3_4_speed", "15")), proc_diff)
            set_bambu_cfg(cfg, "overhang_4_4_speed", str(nz_cfg.get("overhang_4_4_speed", "10")), proc_diff)

        # Zero-Warning 3-Key Process Synchronization
        set_bambu_cfg(cfg, "print_settings_id", proc_id)
        set_bambu_cfg(cfg, "process_settings_id", proc_id)
        set_bambu_cfg(cfg, "default_print_profile", proc_id)

        effective_ams_eco = ams_eco and not dual_support_interface

        # Expand 1..N filament slot arrays cleanly
        _expand_filament_arrays(
            cfg,
            slot_metas,
            fil_diff,
            ams_eco=effective_ams_eco,
            scarf_type=scarf_seam if scarf_seam != "off" else "none",
            cooling_logic=cooling_logic,
            ams_slot_numbers=requested_slots or None,
            printer=printer_key,
            dual_support_interface=dual_support_interface,
        )

        if effective_ams_eco:
            set_bambu_cfg(cfg, "flush_into_infill", "1", proc_diff)
            mach_diff.add("long_retractions_when_cut")
            mach_diff.add("retraction_distances_when_cut")

        zhop_mm = primary_meta["zhop_mm"]
        raw_zhop_proc = str(nz_cfg.get("z_hop_type", ext_cfg.get("z_hop_type_06mm", "Slope Lift") if (is_06 and is_petg) else ext_cfg.get("process_z_hop_type", "Spiral Lift")))
        zhop_proc_type = {
            "Spiral": "Spiral Lift",
            "Normal": "Normal Lift",
            "Slope": "Slope Lift",
            "Auto": "Auto Lift",
        }.get(raw_zhop_proc, raw_zhop_proc)

        # Geometry, Walls, Speeds, Infill, Bridges, Z-Hop & Brim
        set_bambu_cfg(cfg, "xy_hole_compensation", str(ext_cfg.get("xy_hole_compensation_mm", 0)), proc_diff)
        set_bambu_cfg(cfg, "xy_contour_compensation", str(ext_cfg.get("xy_contour_compensation_mm", 0)), proc_diff)
        set_bambu_cfg(cfg, "layer_height", slicing_plan["layer_height"], proc_diff)
        set_bambu_cfg(cfg, "initial_layer_print_height", slicing_plan["initial_layer_height"], proc_diff)
        set_bambu_cfg(cfg, "wall_loops", slicing_plan["wall_loops"], proc_diff)
        set_bambu_cfg(cfg, "bottom_shell_layers", str(nz_cfg.get("bottom_shell_layers", slicing_plan["bottom_shells"])), proc_diff)
        set_bambu_cfg(cfg, "top_shell_layers", str(nz_cfg.get("top_shell_layers", slicing_plan["top_shells"])), proc_diff)
        wall_gen = "classic" if brick_layers else str(nz_cfg.get("wall_generator", slicing_plan["wall_generator"]))
        set_bambu_cfg(cfg, "wall_generator", wall_gen, proc_diff)
        set_bambu_cfg(cfg, "precise_outer_wall", slicing_plan["precise_outer_wall"], proc_diff)
        reduce_cross = nz_cfg.get("reduce_crossing_wall", slicing_plan["reduce_crossing_wall"])
        set_bambu_cfg(cfg, "reduce_crossing_wall", str(int(bool(reduce_cross))), proc_diff)

        if scarf_seam != "off":
            bs_scarf = SCARF_SEAM_MAP.get(str(scarf_seam), "external")
            set_bambu_cfg(cfg, "has_scarf_joint_seam", "1", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_type", bs_scarf, proc_diff)
            set_bambu_cfg(cfg, "seam_slope_conditional", "1", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_entire_loop", "0", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_inner_walls", "1", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_min_length", "10", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_start_height", "10%", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_steps", "10", proc_diff)
            set_bambu_cfg(cfg, "seam_slope_gap", "0", proc_diff)
            set_bambu_cfg(cfg, "apply_scarf_seam_on_circles", "1", proc_diff)
            set_bambu_cfg(cfg, "override_filament_scarf_seam_setting", "1", proc_diff)

        if ironing != "off":
            bs_iron = IRONING_TYPE_MAP.get(str(ironing), "topmost")
            set_bambu_cfg(cfg, "ironing_type", bs_iron, proc_diff)
            set_bambu_cfg(cfg, "ironing_pattern", "rectilinear", proc_diff)
            set_bambu_cfg(cfg, "ironing_speed", "30", proc_diff)
            set_bambu_cfg(cfg, "ironing_spacing", "0.15", proc_diff)
            set_bambu_cfg(cfg, "ironing_inset", "0.21", proc_diff)
            set_bambu_cfg(cfg, "ironing_flow", "18%" if is_petg else "20%", proc_diff)

        if fuzzy_skin != "none":
            bs_fuzzy = FUZZY_SKIN_MAP.get(str(fuzzy_skin), "external")
            bs_noise = str(fuzzy_noise or "classic")
            if bs_noise not in VALID_FUZZY_NOISE:
                raise ValueError(f"Invalid fuzzy_noise '{bs_noise}'. Valid: {VALID_FUZZY_NOISE}")
            set_bambu_cfg(cfg, "fuzzy_skin", bs_fuzzy, proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_point_distance", str(fuzzy_dist), proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_thickness", str(fuzzy_thick), proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_noise_type", bs_noise, proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_scale", str(fuzzy_scale), proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_octaves", str(int(fuzzy_octaves)), proc_diff)
            set_bambu_cfg(cfg, "fuzzy_skin_persistence", str(fuzzy_persistence), proc_diff)

        if slicer_key == "orca":
            # OrcaSlicer 2.5+ expects 'ensure_all' instead of Bambu's 'enabled' enum (M07)
            if str(cfg.get("ensure_vertical_shell_thickness", "")).lower() == "enabled":
                set_bambu_cfg(cfg, "ensure_vertical_shell_thickness", "ensure_all", proc_diff)

        if z_contouring:
            # Native OrcaSlicer 2.5+ Z-Contouring / ZAA settings (write both keys for compatibility)
            set_bambu_cfg(cfg, "z_contouring", "1", proc_diff)
            if slicer_key == "orca":
                set_bambu_cfg(cfg, "zaa_enabled", "1", proc_diff)

        # Bambu Studio 2.9+ Surface Quality & Structural Features
        bs29_cfg = filament.get("bs29_features", {})
        eff_seam_away = seam_away_overhangs if seam_away_overhangs is not None else bool(bs29_cfg.get("seam_placement_away_from_overhangs", True))
        if eff_seam_away:
            set_bambu_cfg(cfg, "seam_placement_away_from_overhangs", "1", proc_diff)

        eff_cb = counterbore_bridging if counterbore_bridging is not None else str(bs29_cfg.get("counterbore_hole_bridging", "none"))
        if eff_cb and eff_cb != "none":
            set_bambu_cfg(cfg, "counterbore_hole_bridging", eff_cb, proc_diff)

        eff_alt_wall = alternate_extra_wall if alternate_extra_wall is not None else bool(bs29_cfg.get("alternate_extra_wall", False))
        if eff_alt_wall:
            set_bambu_cfg(cfg, "alternate_extra_wall", "1", proc_diff)

        eff_embed = embed_wall_infill if embed_wall_infill is not None else bool(bs29_cfg.get("embedding_wall_into_infill", False))
        if eff_embed:
            set_bambu_cfg(cfg, "embedding_wall_into_infill", "1", proc_diff)

        eff_sup_iron = support_ironing if support_ironing is not None else bool(bs29_cfg.get("enable_support_ironing", False))
        if eff_sup_iron and slicing_plan["enable_support"]:
            set_bambu_cfg(cfg, "enable_support_ironing", "1", proc_diff)
            set_bambu_cfg(cfg, "support_ironing_pattern", str(bs29_cfg.get("support_ironing_pattern", "zig-zag")), proc_diff)
            set_bambu_cfg(cfg, "support_ironing_flow", str(bs29_cfg.get("support_ironing_flow", "10%")), proc_diff)
            set_bambu_cfg(cfg, "support_ironing_spacing", str(bs29_cfg.get("support_ironing_spacing", "0.15")), proc_diff)
            set_bambu_cfg(cfg, "support_ironing_speed", str(bs29_cfg.get("support_ironing_speed", "30")), proc_diff)
            set_bambu_cfg(cfg, "support_ironing_inset", str(bs29_cfg.get("support_ironing_inset", "0")), proc_diff)

        # Speeds: nz_cfg -> speeds_cfg -> slicing_plan fallback (wires elegoo_pla_matte etc.)
        outer_spd = nz_cfg.get("outer_wall_speed", speeds_cfg.get("outer_wall_quality" if mode_key == "AESTHETIC_HQ" else "outer_wall_speed"))
        set_bambu_cfg(cfg, "outer_wall_speed", str(outer_spd if outer_spd is not None else ("90" if (is_06 and is_petg) else slicing_plan["outer_wall_speed"])), proc_diff)
        if "outer_wall_acceleration" in nz_cfg:
            set_bambu_cfg(cfg, "outer_wall_acceleration", str(nz_cfg["outer_wall_acceleration"]), proc_diff)
        inner_spd = nz_cfg.get("inner_wall_speed", speeds_cfg.get("inner_wall"))
        set_bambu_cfg(cfg, "inner_wall_speed", str(inner_spd if inner_spd is not None else slicing_plan["inner_wall_speed"]), proc_diff)
        sparse_spd = nz_cfg.get("sparse_infill_speed", speeds_cfg.get("sparse_infill"))
        set_bambu_cfg(cfg, "sparse_infill_speed", str(sparse_spd if sparse_spd is not None else ("145" if is_06 else "240")), proc_diff)
        solid_spd = nz_cfg.get("internal_solid_infill_speed", speeds_cfg.get("solid_infill"))
        set_bambu_cfg(cfg, "internal_solid_infill_speed", str(solid_spd if solid_spd is not None else ("85" if is_06 else "220")), proc_diff)
        top_spd = nz_cfg.get("top_surface_speed", speeds_cfg.get("top_surface"))
        set_bambu_cfg(cfg, "top_surface_speed", str(top_spd if top_spd is not None else ("70" if is_06 else "120")), proc_diff)
        bridge_spd = nz_cfg.get("bridge_speed", ext_cfg.get("bridge_speed_06mm" if is_06 else "bridge_speed_mm_s"))
        set_bambu_cfg(cfg, "bridge_speed", str(bridge_spd if bridge_spd is not None else ("20" if is_06 else slicing_plan["bridge_speed"])), proc_diff)
        bridge_flw = nz_cfg.get("bridge_flow", ext_cfg.get("bridge_flow_06mm" if is_06 else "bridge_flow"))
        set_bambu_cfg(cfg, "bridge_flow", str(bridge_flw if bridge_flw is not None else ("0.92" if is_06 else slicing_plan["bridge_flow"])), proc_diff)

        set_bambu_cfg(cfg, "sparse_infill_density", str(nz_cfg.get("sparse_infill_density", slicing_plan["infill_density"])), proc_diff)
        set_bambu_cfg(cfg, "sparse_infill_pattern", str(nz_cfg.get("sparse_infill_pattern", slicing_plan["infill_pattern"])), proc_diff)
        set_bambu_cfg(cfg, "seam_position", str(nz_cfg.get("seam_position", "back")), proc_diff)
        set_bambu_cfg(cfg, "elefant_foot_compensation", slicing_plan["elefant_foot_compensation"], proc_diff)
        # Machine Z-hop keys belong in mach_diff (NOT proc_diff)
        set_bambu_cfg(cfg, "z_hop", zhop_mm, mach_diff)
        set_bambu_cfg(cfg, "z_hop_types", zhop_proc_type, mach_diff)

        # BS 2.9.2: write reduce_infill_retraction_mode ONLY to proc_diff (avoids ';;_mode' migration corruption!)
        reduce_infill_val = str(ext_cfg.get("reduce_infill_retraction", 0))
        cfg["reduce_infill_retraction"] = reduce_infill_val
        if reduce_infill_val == "0":
            set_bambu_cfg(cfg, "reduce_infill_retraction_mode", "Disabled", proc_diff)
        set_bambu_cfg(cfg, "brim_type", slicing_plan["brim_type"], proc_diff)
        set_bambu_cfg(cfg, "brim_width", slicing_plan["brim_width"], proc_diff)
        set_bambu_cfg(cfg, "brim_object_gap", slicing_plan["brim_object_gap"], proc_diff)

        # Smart Supports + Internal Cavity Protection + True 2-Slot Breakaway Interface
        set_bambu_cfg(cfg, "enable_support", slicing_plan["enable_support"], proc_diff)
        set_bambu_cfg(cfg, "support_on_build_plate_only", slicing_plan["support_on_build_plate_only"], proc_diff)
        set_bambu_cfg(cfg, "support_type", slicing_plan["support_type"], proc_diff)
        set_bambu_cfg(cfg, "support_style", slicing_plan["support_style"], proc_diff)
        set_bambu_cfg(cfg, "tree_support_wall_count", slicing_plan["tree_support_wall_count"], proc_diff)
        set_bambu_cfg(cfg, "tree_support_branch_angle", "45", proc_diff)
        set_bambu_cfg(cfg, "support_threshold_angle", slicing_plan["support_angle"], proc_diff)
        if dual_support_interface:
            set_bambu_cfg(cfg, "support_filament", "0", proc_diff)
            set_bambu_cfg(cfg, "support_interface_filament", "2", proc_diff)
            set_bambu_cfg(cfg, "support_top_z_distance", "0", proc_diff)
            set_bambu_cfg(cfg, "support_bottom_z_distance", "0", proc_diff)
            set_bambu_cfg(cfg, "support_interface_bottom_layers", "2", proc_diff)
            set_bambu_cfg(cfg, "support_interface_top_layers", "2", proc_diff)
            set_bambu_cfg(cfg, "support_interface_spacing", "0", proc_diff)
            set_bambu_cfg(cfg, "enable_prime_tower", "1", proc_diff)
            set_bambu_cfg(cfg, "prime_tower_line_ironing", "1", proc_diff)
            set_bambu_cfg(cfg, "prime_tower_side_scrape", "1", proc_diff)
        else:
            set_bambu_cfg(cfg, "support_top_z_distance", slicing_plan["support_top_z_distance"], proc_diff)

        if color_swaps and len(slot_metas) > 1:
            set_bambu_cfg(cfg, "enable_prime_tower", "1", proc_diff)

        # Bambu Studio 02.09.02.65 X2D multi-filament safety guards:
        # 1) Prime tower MUST stay enabled on multi-filament X2D (enable_prime_tower=0 deterministically
        #    crashes BambuStudio.dll+0x01d2273a with 0xC0000005 STATUS_ACCESS_VIOLATION in flush_plan).
        # 2) Guard change_filament_gcode against uninitialized [flush_length] memory reads that either
        #    emit corrupt M620.10 L<1e15> G-code or smash the stack (0xC0000409) in GCodeProcessor.cpp.
        if is_x2d and len(slot_metas) > 1:
            set_bambu_cfg(cfg, "enable_prime_tower", "1", proc_diff)
            x2d_indep_dual = len(slot_metas) == 2 and cfg.get("filament_nozzle_map") == ["1", "2"]
            raw_cf = cfg.get("change_filament_gcode", "")
            if raw_cf:
                safe_cf = sanitize_x2d_change_filament_gcode(raw_cf, zero_flush=x2d_indep_dual)
                if safe_cf != raw_cf:
                    cfg["change_filament_gcode"] = safe_cf
                    mach_diff.add("change_filament_gcode")

        # Optional Fast-Start / Low-Poop Start G-code (P1S only; X2D uses native 2026 start template)
        if not is_x2d:
            if fast_start:
                cfg["machine_start_gcode"] = apply_fast_start_gcode(cfg.get("machine_start_gcode", ""))
                mach_diff.add("machine_start_gcode")
                print("[*] Fast-Start G-code enabled (skipped redundant mech sweep & trimmed flush purge)")
            elif low_poop_start and not dual_support_interface:
                cfg["machine_start_gcode"] = apply_low_poop_start_gcode(cfg.get("machine_start_gcode", ""))
                mach_diff.add("machine_start_gcode")
                print("[*] Low-Poop Start G-code enabled (30mm startup purge instead of 100mm)")

        if quiet_mode:
            set_bambu_cfg(cfg, "travel_speed", "300", proc_diff)
            set_bambu_cfg(cfg, "default_acceleration", "4500", proc_diff)
            set_bambu_cfg(cfg, "outer_wall_acceleration", "2500", proc_diff)
            set_bambu_cfg(cfg, "inner_wall_acceleration", "3500", proc_diff)
            set_bambu_cfg(cfg, "travel_acceleration", "4500", proc_diff)
            set_bambu_cfg(cfg, "top_surface_acceleration", "2000", proc_diff)
            exh_list = cfg.get("during_print_exhaust_fan_speed", [])
            if isinstance(exh_list, list) and exh_list:
                capped = [str(min(int(float(x)), 30)) if str(x).replace(".", "", 1).isdigit() else "30" for x in exh_list]
                cfg["during_print_exhaust_fan_speed"] = capped
                fil_diff.add("during_print_exhaust_fan_speed")
                # Also cap M106 P3 inside filament_start_gcode so quiet exhaust actually takes effect!
                fsg_list = cfg.get("filament_start_gcode", [])
                if isinstance(fsg_list, list):
                    quiet_pwm = int(round(30 * 255 / 100.0))
                    cfg["filament_start_gcode"] = [
                        re.sub(
                            r"M106\s+P3\s+S(\d+)",
                            lambda m: f"M106 P3 S{min(int(m.group(1)), quiet_pwm)}",
                            str(g),
                        )
                        for g in fsg_list
                    ]
                    fil_diff.add("filament_start_gcode")
            st_gc = str(cfg.get("machine_start_gcode", ""))
            st_gc = re.sub(r"^M300\b.*$", "; muted M300 (quiet mode)", st_gc, flags=re.MULTILINE)
            if "; QUIET_MODE_APPLIED" not in st_gc:
                st_gc = "; QUIET_MODE_APPLIED\n" + st_gc
            cfg["machine_start_gcode"] = st_gc
            mach_diff.add("machine_start_gcode")
            print("[*] Quiet / Night Mode enabled (travel<=300mm/s, accel<=4500mm/s^2, exhaust<=30%)")

        if vent_after_sec and int(vent_after_sec) > 0:
            cfg["machine_end_gcode"] = apply_post_print_venting(cfg.get("machine_end_gcode", ""), int(vent_after_sec))
            mach_diff.add("machine_end_gcode")
            print(f"[*] Post-Print Chamber Venting enabled ({int(vent_after_sec)}s @ 70% exhaust)")

        init_lh_val = float(slicing_plan["initial_layer_height"])
        lh_val_cfg = float(slicing_plan["layer_height"])

        # Single authoritative pause/swap mechanism via Metadata/custom_gcode_per_layer.xml (no double M400 U1!)
        custom_gcode_xml = build_custom_gcode_per_layer_xml(
            pause_at_z=pause_at_z,
            color_swaps=color_swaps,
            init_layer_height=init_lh_val,
            layer_height=lh_val_cfg,
        )

        if color_swaps and len(package_inputs) == 1 and not assemble_parts and primary_mesh is not None:
            import trimesh as _tm
            sorted_swaps = sorted([(float(z), int(slot)) for z, slot in color_swaps], key=lambda item: item[0])
            z_min = float(primary_mesh.bounds[0][2])
            z_max = float(primary_mesh.bounds[1][2])
            cuts = []
            prev_z = z_min - 0.1
            prev_slot = 1
            for z_c, next_slot in sorted_swaps:
                if z_min + 0.04 < z_c < z_max - 0.04 and z_c > prev_z + 0.04:
                    cuts.append((prev_z, z_c, prev_slot))
                    prev_z = z_c
                    prev_slot = next_slot
            cuts.append((prev_z, z_max + 0.1, prev_slot))

            band_paths = []
            band_extruders = []
            for b_idx, (zlo, zhi, b_slot) in enumerate(cuts):
                m_band = primary_mesh.copy()
                if zlo > z_min:
                    m_band = _tm.intersections.slice_mesh_plane(m_band, plane_normal=[0, 0, 1], plane_origin=[0, 0, zlo], cap=True)
                if m_band is not None and len(m_band.faces) > 0 and zhi < z_max:
                    m_band = _tm.intersections.slice_mesh_plane(m_band, plane_normal=[0, 0, -1], plane_origin=[0, 0, zhi], cap=True)
                if m_band is not None and len(m_band.faces) > 0:
                    b_path = staging_dir / f"{model_name}_band_{b_idx}_temp.stl"
                    m_band.export(str(b_path))
                    temp_files.append(b_path)
                    band_paths.append(str(b_path))
                    band_extruders.append(b_slot)
            if len(band_paths) >= 2:
                package_inputs = band_paths
                assemble_parts = True
                part_extruders = band_extruders
                set_bambu_cfg(cfg, "enable_prime_tower", "1", proc_diff)
                print(f"[*] Color-swap Z-band assembly: {len(band_paths)} stacked bands -> extruders {band_extruders}")

        cfg["different_settings_to_system"] = (
            [";".join(sorted(proc_diff))]
            + [";".join(sorted(fil_diff))] * len(slot_metas)
            + [";".join(sorted(mach_diff))]
        )

        plater_label = f"N{nozzle_mm:.1f} h{slicing_plan['layer_height']} {slicing_plan['wall_loops']}W - {model_name}"

        # 5. Native Slicer .3mf Packaging in isolated staging dir (never deletes existing good out_3mf! M06)
        print(f"[*] Packaging & arranging onto 256x256 mm {printer_spec['display_name']} PEI plate ({slicer_exe.name})...")
        cmd_s1 = [str(slicer_exe)]
        if assemble_parts:
            cmd_s1.append("--assemble")
        cmd_s1.extend(["--arrange", "1", "--export-3mf", str(stage1_3mf)] + package_inputs)
        rc1, so1, se1, to1 = _run_slicer_cmd(cmd_s1, timeout=90)
        if to1:
            raise RuntimeError(f"Stage-1 packaging timed out after 90s ({slicer_exe.name})")
        if rc1 != 0 or not stage1_3mf.exists():
            raise RuntimeError(
                f"Stage-1 packaging failed ({_format_slicer_failure(slicer_exe.name, rc1, so1, se1)}): cmd={cmd_s1}"
            )

        rewrite_3mf_project_settings(
            stage1_3mf, stage1_3mf, cfg, plater_name=plater_label,
            object_extruders=object_extruders, part_extruders=part_extruders,
            custom_gcode_xml=custom_gcode_xml,
        )
        cmd_s2 = [str(slicer_exe), "--arrange", "1", "--export-3mf", str(staged_out_3mf), str(stage1_3mf)]
        rc2, so2, se2, to2 = _run_slicer_cmd(cmd_s2, timeout=90)
        if to2:
            raise RuntimeError(f"Stage-2 arrangement timed out after 90s ({slicer_exe.name})")
        if rc2 != 0 or not staged_out_3mf.exists():
            raise RuntimeError(
                f"Stage-2 arrangement failed ({_format_slicer_failure(slicer_exe.name, rc2, so2, se2)}): cmd={cmd_s2}"
            )

        rewrite_3mf_project_settings(
            staged_out_3mf, staged_out_3mf, cfg, plater_name=plater_label,
            object_extruders=object_extruders, part_extruders=part_extruders,
            custom_gcode_xml=custom_gcode_xml,
        )

        # Verify assembled 3MF preserves expected multi-part extents after packaging (H08)
        if expected_assembly_extents is not None:
            import trimesh as _tm
            reimp = _tm.load(str(staged_out_3mf), force="scene")
            reimp_m = reimp.to_geometry() if isinstance(reimp, _tm.Scene) else reimp
            if reimp_m is not None:
                got_ext = sorted(float(x) for x in reimp_m.extents[:2]) + [float(reimp_m.extents[2])]
                exp_ext = sorted(float(x) for x in expected_assembly_extents[:2]) + [float(expected_assembly_extents[2])]
                if any(abs(g - e) > 0.75 for g, e in zip(got_ext, exp_ext)):
                    raise RuntimeError(
                        f"Assembly geometry integrity check failed after 3MF packaging: "
                        f"expected extents ~{[round(x, 2) for x in exp_ext]} mm, "
                        f"reimported {[round(x, 2) for x in got_ext]} mm."
                    )

        # 6. Real Post-Slice G-Code Verification + Deep G-Code Audit (on staged archive BEFORE promoting!)
        if verify_slice:
            print(f"[*] Running headless {slicer_exe.name} CLI slice verification (--slice 0)...")
            slice_verification = verify_slice_with_bambu_cli(
                staged_out_3mf,
                is_petg=is_petg,
                slicer_exe=slicer_exe,
                printer=printer_key,
                expect_z_contouring=bool(z_contouring and slicer_key == "orca"),
            )
            if slice_verification.get("verified"):
                weight_g = slice_verification["exact_weight_g"]
                est_mins = slice_verification["exact_time_min"]
                ga = slice_verification.get("gcode_audit") or {}
                m900_str = f" | M900={ga.get('m900_pa_values')}" if ga.get("m900_pa_values") else ""
                swaps_str = f" | Swaps={ga.get('filament_swaps')}" if ga.get("filament_swaps") else ""
                print(
                    f"[+] CLI Slice Verified OK: {weight_g} g | {est_mins} min | "
                    f"Layer={slice_verification['sliced_layer_height']} mm | "
                    f"Walls={slice_verification['sliced_wall_loops']} | "
                    f"Infill={slice_verification['sliced_infill_pct']}%{m900_str}{swaps_str}"
                )
                for gw in ga.get("warnings", []):
                    print(f"    [!] G-Code Warning: {gw}")
            else:
                print(f"[X] CLI Slice verification FAILED: {slice_verification.get('reason')}")
                for pa in slice_verification.get("plate_audits") or []:
                    for ge in pa.get("issues", []):
                        print(f"    [X] G-Code Issue ({pa.get('file', 'plate')}): {ge}")

        if not slice_verification.get("verified"):
            vol_cm3 = sum(
                (m.volume / 1000.0 if (m.is_watertight and m.volume > 0) else 30.0)
                for m in oriented_meshes if m is not None
            ) or 30.0
            density = float(primary_meta["density_str"])
            weight_g = round(vol_cm3 * density * (0.35 + (slicing_plan["wall_loops"] * 0.05)), 1)
            est_mins = round((vol_cm3 * 1000.0 * 0.4 / float(primary_meta["vol_speed"])) / 60.0 + 8.0, 1)

        if verify_slice and not slice_verification.get("verified"):
            # Do NOT overwrite any existing good out_3mf on failed slice verification (M06/H10)!
            release_passed = False
            print(f"\n[X] BUILD FAILED — NOT PRODUCTION-READY ({printer_spec['display_name'].upper()}):")
            print(f"    - Failure Reason: {slice_verification.get('reason')}")
            print(f"    - Existing output preserved untouched: {out_3mf}")
            print(f"    - Estimated Usage (UNVERIFIED): {weight_g} g | {est_mins} min\n")
            return {
                "project_3mf": None,
                "release_passed": False,
                "printer": printer_key,
                "qa_sheet": None,
                "dfm_report": primary_dfm,
                "slice_verification": slice_verification,
                "plan": slicing_plan,
                "material": filament["name"],
                "nozzle_mm": nozzle_mm,
                "weight_g": weight_g,
                "time_min": est_mins,
                "orient_info": orient_info,
            }

        # 7. Render 6-View Studio & Cavity QA Sheet on staged archive, then atomically promote pair (M06/H10/V06)!
        staged_qa_dir = staging_dir / "renders"
        staged_qa_dir.mkdir(parents=True, exist_ok=True)
        qa_tmp = render_multiview(str(staged_out_3mf), str(staged_qa_dir), printer=printer_key)
        renders_dir.mkdir(parents=True, exist_ok=True)

        is_draft = not verify_slice
        # Never overwrite an existing released .3mf or its QA sheet with an unverified draft (H10/V06)!
        if is_draft and out_3mf.exists():
            target_3mf = out_3mf.with_name(f"{out_3mf.stem}.draft.3mf")
            final_qa_path = renders_dir / f"{qa_identity}.draft_QA_SHEET.png"
        elif is_draft:
            target_3mf = out_3mf
            final_qa_path = renders_dir / f"{qa_identity}.draft_QA_SHEET.png"
        else:
            target_3mf = out_3mf
            final_qa_path = renders_dir / f"{qa_identity}_QA_SHEET.png"

        # Paired promotion with unique per-attempt rollback backup outside staging_dir (V06/R3):
        # If QA promotion fails AND restoring the prior .3mf also fails, KEEP this attempt's backup
        # on disk and NEVER overwrite or delete prior unresolved .rollback.*.bak files on retry!
        backup_3mf = work_out_dir / f"{target_3mf.name}.rollback.{os.getpid()}.{uuid.uuid4().hex[:12]}.bak"
        had_prev_3mf = target_3mf.exists()
        if had_prev_3mf:
            shutil.copy2(target_3mf, backup_3mf)

        os.replace(staged_out_3mf, target_3mf)
        try:
            os.replace(qa_tmp["sheet_path"], final_qa_path)
        except Exception as qa_exc:
            # Roll back .3mf so project and QA sheet stay synchronized!
            try:
                if had_prev_3mf and backup_3mf.exists():
                    os.replace(backup_3mf, target_3mf)
                else:
                    target_3mf.unlink(missing_ok=True)
            except Exception as rb_exc:
                raise RuntimeError(
                    f"Failed to promote QA sheet ({qa_exc}) AND failed to roll back prior 3MF ({rb_exc}). "
                    f"Recover prior project from retained backup: {backup_3mf}"
                ) from qa_exc
            raise
        else:
            if backup_3mf.exists():
                backup_3mf.unlink(missing_ok=True)

        qa_res = {"sheet_path": str(final_qa_path), "placement_bounds_mm": qa_tmp.get("placement_bounds_mm")}
        release_passed = bool(slice_verification.get("verified"))
        draft_built = True
        published_3mf = target_3mf
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    status_banner = (
        f"[+] PRODUCTION-READY {printer_spec['display_name'].upper()} PROJECT:"
        if release_passed
        else f"[!] UNVERIFIED DRAFT {printer_spec['display_name'].upper()} PROJECT (slice verification skipped):"
    )
    print(f"\n{status_banner}")
    print(f"    - Output .3mf:    {published_3mf}")
    print(f"    - Printer:        {printer_spec['display_name']} ({'Dual-Nozzle' if is_x2d else 'Single-Nozzle'})")
    print(f"    - Filament:       {filament['name']} (Bed {primary_meta['bed_temp']}C / Nozzle {primary_meta['nozzle_other']}C / Flow {primary_meta['flow_ratio']} / PA K={primary_meta['pa_k']})")
    print(f"    - Process:        {proc_id} ({slicing_plan['wall_loops']} walls, {slicing_plan['infill_density']} {slicing_plan['infill_pattern']})")
    print(f"    - Supports/Brim:  Supports={'ON' if slicing_plan['enable_support'] else 'OFF'} (BuildPlateOnly={slicing_plan['support_on_build_plate_only']}) | Brim={slicing_plan['brim_type']}")
    print(f"    - Usage:          {weight_g} g | {est_mins} min ({'CLI G-code verified' if release_passed else 'UNVERIFIED estimate'})")
    print(f"    - 6-View QA Card: {qa_res['sheet_path']}\n")

    return {
        "project_3mf": str(published_3mf),
        "release_passed": release_passed,
        "is_draft": is_draft,
        "draft_built": draft_built,
        "printer": printer_key,
        "qa_sheet": qa_res["sheet_path"],
        "dfm_report": primary_dfm,
        "slice_verification": slice_verification,
        "plan": slicing_plan,
        "material": filament["name"],
        "nozzle_mm": nozzle_mm,
        "weight_g": weight_g,
        "time_min": est_mins,
        "orient_info": orient_info,
    }


def main():
    parser = argparse.ArgumentParser(description="Master Bambu Studio Slicer with DFM Cavity Guard & CLI Verification")
    parser.add_argument("models", nargs="+", help="One or more 3D model files (.step, .stl, .3mf)")
    parser.add_argument("--out", help="Custom output .3mf filename inside output/", default=None)
    parser.add_argument("--mode", choices=["auto", "aesthetic", "mechanical", "precision", "draft"], default="auto")
    parser.add_argument("--prompt", help="Natural language prompt for intent inference", default=None)
    parser.add_argument(
        "--material",
        choices=discover_material_choices(),
        default="black_petg_hf_calibrated",
        help="Calibrated profile name/alias from profiles/*.json (or 'auto' to resolve from Spool Ledger / AMS)",
    )
    parser.add_argument("--nozzle", type=float, choices=[0.2, 0.4, 0.6, 0.8], default=0.4, help="P1S nozzle diameter in mm (0.2, 0.4, 0.6, or 0.8)")
    parser.add_argument("--quality", help="Override layer height (0.08, 0.12, 0.16, 0.20, 0.24)", default=None)
    parser.add_argument("--ams-slot", type=int, choices=[1, 2, 3, 4], help="Sync primary filament from live AMS slot (1-4)", default=None)
    parser.add_argument("--ams-slots", nargs="+", type=int, choices=[1, 2, 3, 4], help="Multi-slot AMS mapping for multi-object/dual builds", default=None)
    parser.add_argument("--print-sequence", choices=["by-layer", "by-object"], default="by-layer")
    parser.add_argument("--supports", choices=["auto", "on", "off"], default="auto", help="Support generation policy (default: smart auto)")
    parser.add_argument("--no-orient", action="store_true", help="Keep exact input orientation")
    parser.add_argument("--lock-z", action="store_true", help="Lock vertical Z axis during orientation")
    parser.add_argument("--dual", action="store_true", help="True 2-slot PLA/PETG zero-gap breakaway support interface")
    parser.add_argument("--interface-material", default=None, help="Explicit support-interface material preset for --dual")
    parser.add_argument("--skip-slice-verify", action="store_true", help="Skip headless Bambu Studio CLI G-code verification")
    parser.add_argument("--allow-plugged", action="store_true", help="Bypass plugged-cavity DFM blocker")
    parser.add_argument("--pause-at-z", nargs="+", type=float, default=None, help="Inject M400 U1 pauses at target Z height(s) in mm")
    parser.add_argument("--color-swap", nargs="+", default=None, help="Height-triggered AMS filament swaps as Z:SLOT (e.g. 1.2:2 2.4:3)")
    parser.add_argument("--scarf-seam", choices=["off", "external", "all", "contour", "contour_and_hole"], default="off", help="Enable Bambu Scarf Joint seam")
    parser.add_argument("--ironing", choices=["off", "top", "topmost", "solid", "all"], default="off", help="Enable calibrated top-surface ironing")
    parser.add_argument("--fuzzy-skin", choices=["none", "external", "outer", "all", "allwalls"], default="none", help="Enable fuzzy skin texture")
    parser.add_argument("--fuzzy-dist", type=float, default=0.8, help="Fuzzy skin point distance (mm)")
    parser.add_argument("--fuzzy-thick", type=float, default=0.3, help="Fuzzy skin displacement thickness (mm)")
    parser.add_argument(
        "--fuzzy-noise",
        choices=list(VALID_FUZZY_NOISE),
        default="classic",
        help="Bambu Studio 2.9 procedural fuzzy skin noise algorithm",
    )
    parser.add_argument("--fuzzy-scale", type=float, default=1.0, help="Fuzzy skin noise scale")
    parser.add_argument("--fuzzy-octaves", type=int, default=4, help="Fuzzy skin noise octaves")
    parser.add_argument("--fuzzy-persistence", type=float, default=0.5, help="Fuzzy skin noise persistence")
    parser.add_argument("--support-ironing", dest="support_ironing", action="store_true", default=None, help="Iron support interface top layers (Bambu Studio 2.9+)")
    parser.add_argument("--no-support-ironing", dest="support_ironing", action="store_false", help="Disable support interface ironing")
    parser.add_argument(
        "--counterbore-bridging",
        choices=["none", "partiallybridge", "sacrificiallayer"],
        default=None,
        help="Native Bambu Studio 2.8+ counterbore hole bridging mode",
    )
    parser.add_argument(
        "--cooling-logic",
        choices=["auto", "uniform_cooling", "consistent_surface"],
        default="auto",
        help="Filament slowdown cooling logic ('consistent_surface' eliminates sheen bands on Black PETG)",
    )
    parser.add_argument("--alternate-extra-wall", dest="alternate_extra_wall", action="store_true", default=None, help="Add alternating extra perimeter wall to lock walls into infill")
    parser.add_argument("--embed-wall-infill", dest="embed_wall_infill", action="store_true", default=None, help="Embed inner wall into sparse infill for stronger shell bonding")
    parser.add_argument("--no-seam-away-overhangs", dest="seam_away_overhangs", action="store_false", default=None, help="Allow Z-seams on overhang segments (default follows profile / keeps away)")
    parser.add_argument("--ams-eco", dest="ams_eco", action="store_true", default=True, help="Enable long retraction when cut (14mm), flush_into_infill, and 0.65 flush multiplier (default: on)")
    parser.add_argument("--no-ams-eco", dest="ams_eco", action="store_false", help="Disable AMS eco-flush / use stock 1.0 flush multiplier")
    parser.add_argument("--brick-layers", action="store_true", help="Prepare classic walls + disabled arc fitting for BrickLayers G-code post-processing")
    parser.add_argument("--assemble", action="store_true", help="Assemble multiple input meshes as sub-parts of one multi-extruder object")
    parser.add_argument("--fast-start", action="store_true", help="Use optimized fast-start machine G-code (skips redundant mech sweep & trims flush)")
    parser.add_argument("--no-low-poop", dest="low_poop_start", action="store_false", default=True, help="Keep stock 100mm startup poop purge")
    parser.add_argument("--quiet", action="store_true", help="Enable Night/Quiet mode (reduced travel/accelerations & exhaust fan <= 30%%)")
    parser.add_argument("--vent-after", type=int, default=0, help="Post-print chamber exhaust venting duration in seconds (e.g. 180)")
    parser.add_argument("--slicer", choices=["bambu", "orca"], default="bambu", help="Slicer CLI engine ('bambu' = Bambu Studio 2.9.2, 'orca' = OrcaSlicer 2.5+)")
    parser.add_argument("--z-contouring", action="store_true", help="Enable native OrcaSlicer 2.5+ Z-Contouring (ZAA) for smooth shallow slopes")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target Bambu Lab printer ('p1s' or 'x2d', default from DEFAULT_PRINTER in .env)")
    parser.add_argument("--chamber-temp", type=int, default=None, help="Active chamber heater target °C on Bambu Lab X2D (0-65 °C; ignored on P1S)")
    args = parser.parse_args()

    parsed_swaps = None
    if args.color_swap:
        parsed_swaps = []
        for item in args.color_swap:
            parts = str(item).split(":")
            if len(parts) != 2:
                raise ValueError(f"Invalid --color-swap format '{item}' (expected Z:SLOT, e.g. 1.2:2)")
            parsed_swaps.append((float(parts[0]), int(parts[1])))

    res = build_bambu_project(
        input_files=args.models,
        output_filename=args.out,
        material_name=args.material,
        nozzle_mm=args.nozzle,
        mode=args.mode,
        user_prompt=args.prompt,
        quality=args.quality,
        enable_auto_orient=not args.no_orient,
        supports_policy=args.supports,
        dual_support_interface=args.dual,
        interface_material=args.interface_material,
        ams_slot=args.ams_slot,
        ams_slots=args.ams_slots,
        print_sequence=args.print_sequence,
        lock_z_axis=args.lock_z,
        verify_slice=not args.skip_slice_verify,
        allow_plugged_cavity=args.allow_plugged,
        pause_at_z=args.pause_at_z,
        color_swaps=parsed_swaps,
        scarf_seam=args.scarf_seam,
        ironing=args.ironing,
        fuzzy_skin=args.fuzzy_skin,
        fuzzy_dist=args.fuzzy_dist,
        fuzzy_thick=args.fuzzy_thick,
        fuzzy_noise=args.fuzzy_noise,
        fuzzy_scale=args.fuzzy_scale,
        fuzzy_octaves=args.fuzzy_octaves,
        fuzzy_persistence=args.fuzzy_persistence,
        ams_eco=args.ams_eco,
        brick_layers=args.brick_layers,
        assemble_parts=args.assemble,
        fast_start=args.fast_start,
        low_poop_start=args.low_poop_start,
        quiet_mode=args.quiet,
        vent_after_sec=args.vent_after,
        support_ironing=args.support_ironing,
        counterbore_bridging=args.counterbore_bridging,
        cooling_logic=args.cooling_logic,
        alternate_extra_wall=args.alternate_extra_wall,
        seam_away_overhangs=args.seam_away_overhangs,
        embed_wall_infill=args.embed_wall_infill,
        slicer=args.slicer,
        z_contouring=args.z_contouring,
        printer=args.printer,
        chamber_temp=args.chamber_temp,
    )
    if args.skip_slice_verify:
        if not res.get("draft_built", False):
            sys.exit(1)
    elif not res.get("release_passed", False) or not res["slice_verification"].get("verified", False):
        sys.exit(1)


if __name__ == "__main__":
    main()
