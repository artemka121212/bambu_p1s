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
import os
import re
import subprocess
import sys
import tempfile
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
P1S_START_GCODE_TEMPLATES = {
    "0.2": Path(r"C:\Program Files\Bambu Studio\resources\profiles\BBL\machine\Bambu Lab P1S 0.2 nozzle template machine_start_gcode.json"),
    "0.6": Path(r"C:\Program Files\Bambu Studio\resources\profiles\BBL\machine\Bambu Lab P1S 0.6 nozzle template machine_start_gcode.json"),
    "0.8": Path(r"C:\Program Files\Bambu Studio\resources\profiles\BBL\machine\Bambu Lab P1S 0.8 nozzle template machine_start_gcode.json"),
}
P1S_06_START_GCODE_JSON = P1S_START_GCODE_TEMPLATES["0.6"]
REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
PROFILES_DIR = REPO_ROOT / "profiles"
BASE_P1S_CONFIG_PATH = PROFILES_DIR / "bambu_p1s_04_base_config.json"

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


def load_base_p1s_config() -> dict:
    if BASE_P1S_CONFIG_PATH.exists():
        raw = json.loads(BASE_P1S_CONFIG_PATH.read_text(encoding="utf-8"))
        for k, v in list(raw.items()):
            if isinstance(v, list):
                raw[k] = [str(x) for x in v]
            elif v is not None:
                raw[k] = str(v)
        return raw
    return {}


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


def discover_material_choices() -> list[str]:
    """Dynamically discovers all calibrated profiles/*.json stems and aliases."""
    names = set(PROFILE_ALIASES.keys()) | set(PROFILE_ALIASES.values()) | {"auto"}
    if PROFILES_DIR.exists():
        for p in PROFILES_DIR.glob("*.json"):
            stem = p.stem.lower()
            if "base_config" in stem or "spools" in stem or "print_history" in stem:
                continue
            names.add(stem)
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    pid = str(data.get("preset_id", "")).strip().lower()
                    if pid:
                        names.add(pid)
                    for alias in data.get("aliases", []) or []:
                        a = str(alias).strip().lower()
                        if a:
                            names.add(a)
            except Exception:
                pass
    return sorted(names)


def apply_fast_start_gcode(start_gcode: str) -> str:
    """
    Safely trims redundant startup routines (repeated vibration sweep & double 50mm flush)
    while preserving homing, AMS load, M412 runout detection, nozzle wipe, ABL gate, and PEI Z-offset.
    """
    gc = str(start_gcode or "")
    gc = re.sub(
        r";=+\s*mech mode fast check=+\s*.*?;=+\s*f?mech mode fast check=+",
        ";===== FAST_START: skipped redundant mech mode sweep (keeping stored calibration) =====\nM975 S1 ; keep vibration suppression\n",
        gc,
        flags=re.DOTALL | re.IGNORECASE,
    )
    gc = re.sub(
        r"G92 E0\s*\nG1 E50 F200\s*\nM400\s*\nM104 S\[nozzle_temperature_initial_layer\]\s*\nG92 E0\s*\nG1 E50 F200",
        "M104 S[nozzle_temperature_initial_layer]\nG92 E0\nG1 E25 F240 ; FAST_START concise purge",
        gc,
        count=1,
    )
    if "; FAST_START_APPLIED" not in gc:
        gc = "; FAST_START_APPLIED\n" + gc
    return gc


def apply_low_poop_start_gcode(start_gcode: str) -> str:
    """
    Reduces the stock 100mm double startup poop purge (E50 + E50) to a single 30mm purge (E30),
    while keeping M109 S250, homing, nozzle wipe, ABL, and mech mode fast check intact.
    """
    gc = str(start_gcode or "")
    gc = re.sub(
        r"G92 E0\s*\nG1 E50 F200\s*\nM400\s*\nM104 S\[nozzle_temperature_initial_layer\]\s*\nG92 E0\s*\nG1 E50 F200",
        "M104 S[nozzle_temperature_initial_layer]\nG92 E0\nG1 E30 F240 ; LOW_POOP_START concise 30mm purge (vs 100mm stock)",
        gc,
        count=1,
    )
    if "; LOW_POOP_START_APPLIED" not in gc:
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


def load_filament_profile(preset_name: str) -> dict:
    query = (preset_name or "black_petg_hf_calibrated").lower().replace("-", "_").replace("+", "_plus").replace(" ", "_")
    mapped = PROFILE_ALIASES.get(query, query)
    exact_path = PROFILES_DIR / f"{mapped}.json"
    if exact_path.exists():
        return json.loads(exact_path.read_text(encoding="utf-8"))

    # Match exact preset_id or JSON aliases first (e.g. petg_rapid_bs29, elegoo_petg_rapid)
    candidates = []
    for p in sorted(PROFILES_DIR.glob("*.json")):
        stem = p.stem.lower()
        if "base_config" in stem or "spools" in stem or "print_history" in stem:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        pid = str(data.get("preset_id", "")).strip().lower()
        aliases = {str(a).strip().lower() for a in (data.get("aliases") or []) if str(a).strip()}
        if mapped == pid or query == pid or mapped in aliases or query in aliases:
            return data
        candidates.append((stem, data))

    for stem, data in candidates:
        if mapped in stem or query in stem:
            return data

    fallback = PROFILES_DIR / "black_petg_hf_calibrated.json"
    if not fallback.exists():
        fallback = PROFILES_DIR / "bambu_petg_basic.json"
    return json.loads(fallback.read_text(encoding="utf-8"))


def _resolve_filament_meta(
    material_name: str,
    nozzle_mm: float,
    ams_info: dict = None,
    base_filament_start_gcode: str = "; filament start gcode",
) -> dict:
    """Computes schema-ready scalar strings for one filament slot."""
    filament = load_filament_profile(material_name)
    temps = filament.get("temperatures", {})
    ext_cfg = filament.get("extrusion", {})
    cool_cfg = filament.get("cooling", {})
    vol_speed = str(filament.get("volumetric_limits", {}).get("max_volumetric_speed_standard_mm3_s", 22.0))

    is_petg = "petg" in filament.get("material", material_name).lower()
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
    bed_temp = str(nz_cfg.get("bed_temp", temps.get("bed_textured_pei", 75 if is_petg else 55)))
    flow_ratio = str(nz_cfg.get("flow_ratio", ext_cfg.get("flow_ratio", 0.96 if is_petg else 0.98)))
    density_str = str(filament.get("density_g_cm3", 1.28 if is_petg else 1.24))
    if "max_volumetric_speed_mm3_s" in nz_cfg:
        vol_speed = str(nz_cfg["max_volumetric_speed_mm3_s"])
    elif is_02 and is_petg:
        vol_speed = "1.8"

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

    if "filament_settings_id" in nz_cfg:
        fil_id = str(nz_cfg["filament_settings_id"])
        fil_code = str(nz_cfg.get("filament_id_code", "GFG02"))
    elif is_02:
        fil_id = "Bambu PETG HF @BBL X1C 0.2 nozzle" if is_petg else "Bambu PLA Basic @BBL X1C 0.2 nozzle"
        fil_code = "GFG02" if is_petg else "GFA00"
    elif is_06:
        fil_id = "Generic PETG HF @BBL P1S 0.6 nozzle" if is_petg else "Bambu PLA Basic @BBL P1S 0.6 nozzle"
        fil_code = "GFSG96" if is_petg else "GFA00"
    elif is_08:
        fil_id = "Bambu PETG HF @BBL X1C 0.8 nozzle" if is_petg else "Bambu PLA Basic @BBL X1C 0.8 nozzle"
        fil_code = "GFG02" if is_petg else "GFA00"
    else:
        fil_id = "Bambu PETG HF @BBL P1S 0.4 nozzle" if is_petg else "Bambu PLA Basic @BBL P1S 0.4 nozzle"
        fil_code = "GFG02" if is_petg else "GFA00"

    mat_type = "PETG" if is_petg else "PLA"
    retract_len = str(nz_cfg.get("retraction_length_mm", ext_cfg.get("retraction_length_06mm", 0.6) if (is_06 and is_petg) else ext_cfg.get("retraction_length_mm", 0.8)))
    retract_spd = str(int(round(float(nz_cfg.get("retraction_speed_mm_s", ext_cfg.get("retraction_speed_06mm", ext_cfg.get("retraction_speed_mm_s", 35)) if (is_06 and is_petg) else ext_cfg.get("retraction_speed_mm_s", 35))))))
    zhop_mm = str(nz_cfg.get("z_hop_mm", ext_cfg.get("z_hop_06mm", 0.25) if (is_06 and is_petg) else ext_cfg.get("z_hop_mm", 0.4)))
    raw_zhop_fil = str(nz_cfg.get("z_hop_type", ext_cfg.get("z_hop_type_06mm", "Slope Lift") if (is_06 and is_petg) else ext_cfg.get("z_hop_type", "Spiral Lift")))
    zhop_fil_type = {
        "Spiral": "Spiral Lift",
        "Normal": "Normal Lift",
        "Slope": "Slope Lift",
        "Auto": "Auto Lift",
    }.get(raw_zhop_fil, raw_zhop_fil)

    clean_s = "\n".join(
        ln for ln in str(base_filament_start_gcode or "; filament start gcode").splitlines()
        if not ln.strip().startswith("M900 ") and "Calibrated " not in ln
    ).rstrip()
    if ext_cfg.get("inject_m900_start_gcode", is_petg):
        nozzle_mat = nz_cfg.get("nozzle_material", "stainless steel" if is_02 else "hardened steel")
        pa_note = f"M900 K{pa_k} ; Calibrated {filament['name']} PA ({nz_key}mm {nozzle_mat})"
        start_gcode = f"{clean_s}\n{pa_note}"
    else:
        start_gcode = clean_s

    return {
        "filament": filament,
        "nz_cfg": nz_cfg,
        "is_petg": is_petg,
        "fil_id": fil_id,
        "fil_code": fil_code,
        "mat_type": mat_type,
        "color_hex": color_hex,
        "density_str": density_str,
        "nozzle_init": nozzle_init,
        "nozzle_other": nozzle_other,
        "bed_temp": bed_temp,
        "vol_speed": vol_speed,
        "flow_ratio": flow_ratio,
        "pa_k": pa_k,
        "retract_len": retract_len,
        "retract_spd": retract_spd,
        "zhop_mm": zhop_mm,
        "zhop_fil_type": zhop_fil_type,
        "fan_min": str(nz_cfg.get("fan_min_speed", cool_cfg.get("part_fan_min", 25 if is_petg else 100))),
        "fan_max": str(nz_cfg.get("fan_max_speed", cool_cfg.get("part_fan_max_06mm", 55) if (is_06 and is_petg) else cool_cfg.get("part_fan_max", 45 if is_petg else 100))),
        "fan_off_layers": str(nz_cfg.get("fan_off_first_layers", cool_cfg.get("fan_off_first_layers", 1))),
        "full_fan_layer": str(nz_cfg.get("full_fan_speed_layer", cool_cfg.get("full_fan_speed_layer", 3 if is_petg else 0))),
        "retract_min_travel": str(nz_cfg.get("retraction_minimum_travel_mm", ext_cfg.get("retraction_minimum_travel_mm", 1.0))),
        "slow_min_speed": str(nz_cfg.get("slow_down_min_speed", cool_cfg.get("slow_down_min_speed", 15 if is_petg else 20))),
        "aux_fan": str(nz_cfg.get("auxiliary_fan_speed", cool_cfg.get("auxiliary_fan_speed", 0 if is_petg else 60))),
        "exhaust_fan": str(nz_cfg.get("exhaust_fan_speed", cool_cfg.get("exhaust_fan_speed", 40 if is_petg else 70))),
        "slow_layer_s": str(nz_cfg.get("slow_down_layer_time_s", cool_cfg.get("slow_down_layer_time_06mm_s", 6) if (is_06 and is_petg) else cool_cfg.get("slow_down_layer_time_s", 8 if is_petg else 4))),
        "overhang_fan": str(nz_cfg.get("overhang_fan_speed", cool_cfg.get("overhang_fan_speed", 100))),
        "overhang_thresh": str(nz_cfg.get("overhang_fan_threshold", cool_cfg.get("overhang_fan_threshold", "50%"))),
        "start_gcode": start_gcode,
        "end_gcode": str(nz_cfg.get("filament_end_gcode", ext_cfg.get("filament_end_gcode", "; filament end gcode \n\n"))),
        "temp_vitrif": "70" if is_petg else "45",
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
):
    """
    Populates per-filament list[str] entries for N >= 1 slots while preserving Bambu C++ schema.
    Computes luminance-aware flush matrix for same-material swaps and keeps incompatible PLA/PETG at 750 mm^3.
    """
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
        "textured_plate_temp": [m["bed_temp"] for m in slot_metas],
        "textured_plate_temp_initial_layer": [m["bed_temp"] for m in slot_metas],
        "hot_plate_temp": [m["bed_temp"] for m in slot_metas],
        "hot_plate_temp_initial_layer": [m["bed_temp"] for m in slot_metas],
        "bed_temperature": [m["bed_temp"] for m in slot_metas],
        "bed_temperature_initial_layer": [m["bed_temp"] for m in slot_metas],
        "filament_max_volumetric_speed": [m["vol_speed"] for m in slot_metas],
        "filament_flow_ratio": [m["flow_ratio"] for m in slot_metas],
        "enable_pressure_advance": ["1"] * n,
        "pressure_advance": [m["pa_k"] for m in slot_metas],
        "filament_retraction_length": [m["retract_len"] for m in slot_metas],
        "filament_retraction_speed": [m["retract_spd"] for m in slot_metas],
        "filament_z_hop": [m["zhop_mm"] for m in slot_metas],
        "filament_z_hop_types": [m["zhop_fil_type"] for m in slot_metas],
        "fan_min_speed": [m["fan_min"] for m in slot_metas],
        "fan_max_speed": [m["fan_max"] for m in slot_metas],
        "close_fan_the_first_x_layers": [m["fan_off_layers"] for m in slot_metas],
        "full_fan_speed_layer": [m["full_fan_layer"] for m in slot_metas],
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

    if scarf_type and scarf_type != "none":
        per_slot_keys["filament_scarf_seam_type"] = [str(scarf_type)] * n

    if ams_eco:
        # Machine extruder arrays stay at base extruder length (2); per-filament arrays use length n
        cfg["long_retractions_when_cut"] = ["1"] * max(1, len(cfg.get("long_retractions_when_cut", ["0", "0"])))
        cfg["retraction_distances_when_cut"] = ["14"] * max(1, len(cfg.get("retraction_distances_when_cut", ["18", "18"])))
        per_slot_keys["filament_long_retractions_when_cut"] = ["1"] * n
        per_slot_keys["filament_retraction_distances_when_cut"] = ["14"] * n

    tracked_fil_keys = {
        "nozzle_temperature_initial_layer",
        "nozzle_temperature",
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
        "filament_z_hop",
        "filament_z_hop_types",
        "fan_min_speed",
        "fan_max_speed",
        "close_fan_the_first_x_layers",
        "full_fan_speed_layer",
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

    # Expand remaining 1- or 2-element filament arrays in base config to exact length n when n > 1
    if n > 1:
        cfg["filament_colour_type"] = ["1"] * n
        cfg["filament_is_support"] = ["0"] * n
        cfg["filament_soluble"] = ["0"] * n
        cfg["filament_map"] = [str(i + 1) for i in range(n)]
        cfg["filament_self_index"] = ["1"] * n
        cfg["filament_printable"] = ["3"] * n
        cfg["filament_diameter"] = ["1.75"] * n
        cfg["filament_minimal_purge_on_wipe_tower"] = ["15"] * n
        cfg["filament_prime_volume"] = ["45"] * n
        cfg["filament_volume_map"] = [str(i) for i in range(n)]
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
        cfg["first_x_layer_fan_speed"] = ["0"] * n
        cfg["slow_down_for_layer_cooling"] = ["1"] * n
        for k, v in list(cfg.items()):
            if k.startswith("filament_") and isinstance(v, list) and len(v) in (1, 2) and len(v) != n:
                cfg[k] = [v[0]] * n
        for fk in (
            "chamber_temperatures",
            "default_filament_colour",
            "enable_overhang_bridge_fan",
            "no_slow_down_for_cooling_on_outwalls",
            "nozzle_temperature_range_high",
            "nozzle_temperature_range_low",
            "overhang_threshold_participating_cooling",
            "pre_start_fan_time",
            "reduce_fan_stop_start_freq",
            "required_nozzle_HRC",
        ):
            if isinstance(cfg.get(fk), list) and len(cfg[fk]) == 1:
                cfg[fk] = [cfg[fk][0]] * n
        cfg["flush_volumes_vector"] = ["140"] * (2 * n)
        same_family = len({m["mat_type"] for m in slot_metas}) == 1
        cfg["flush_multiplier"] = ["0.65" if (ams_eco and same_family) else "1"]
        # Safe luminance-aware purge matrix: high purge (750 mm^3) between incompatible materials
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
    tmp_zip = dst_3mf.with_suffix(".rewrite.tmp.zip")
    cfg_bytes = json.dumps(new_cfg, indent=4, ensure_ascii=False).encode("utf-8")
    clean_label = sanitize_bambu_name(plater_name)[:42] if plater_name else None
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
    if dst_3mf.exists():
        dst_3mf.unlink()
    tmp_zip.rename(dst_3mf)


def verify_slice_with_bambu_cli(project_3mf: Path, is_petg: bool = False) -> dict:
    """
    Runs real headless Bambu Studio slicing (--slice 0) into an auto-cleaned temp folder,
    checks return_code == 0 and warning_message, runs gcode_inspector.py on the sliced G-code,
    and extracts exact filament grams and print minutes.
    """
    if not BAMBU_STUDIO_PATH.exists():
        return {"verified": False, "reason": "Bambu Studio executable not found"}

    with tempfile.TemporaryDirectory() as td:
        cmd = [str(BAMBU_STUDIO_PATH), "--slice", "0", "--outputdir", td, str(project_3mf)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/IM", "bambu-studio.exe"], capture_output=True)
            return {"verified": False, "reason": "Bambu Studio CLI --slice 0 timed out after 90s"}
        rj_path = Path(td) / "result.json"
        gcode_files = sorted(Path(td).glob("*.gcode"))
        gcode_exists = len(gcode_files) > 0

        if proc.returncode != 0 or not rj_path.exists():
            return {
                "verified": False,
                "return_code": proc.returncode,
                "reason": f"Bambu CLI exited with code {proc.returncode}"
            }

        data = json.loads(rj_path.read_text(encoding="utf-8"))
        rc = data.get("return_code", -1)
        plates = data.get("sliced_plates", [])
        if rc != 0 or not plates:
            return {
                "verified": False,
                "return_code": rc,
                "reason": data.get("error_string", "Unknown slicer error")
            }

        p0 = plates[0]
        warn_msg = (p0.get("warning_message") or "").strip()
        fils = p0.get("filaments", [])
        used_g = sum(float(f.get("total_used_g", 0.0)) for f in fils)
        pred_sec = float(
            p0.get("total_predication")
            or p0.get("total_prediction")
            or p0.get("main_predication")
            or 0.0
        )
        feat_times = p0.get("feature_type_times", {})

        gcode_audit = None
        if gcode_files:
            try:
                gcode_audit = inspect_gcode(str(gcode_files[0]), is_petg=is_petg)
            except Exception as ex:
                gcode_audit = {"error": str(ex)}

        return {
            "verified": True,
            "gcode_generated": gcode_exists,
            "warning_message": warn_msg,
            "sliced_layer_height": round(float(data.get("layer_height", 0.0)), 3),
            "sliced_wall_loops": int(data.get("wall_loops", 0)),
            "sliced_infill_pct": round(float(data.get("sparse_infill_density", 0.0)), 1),
            "exact_weight_g": round(used_g, 2),
            "exact_time_min": round(pred_sec / 60.0, 1),
            "bridge_time_s": round(float(feat_times.get("Bridge", 0.0)), 1),
            "overhang_wall_time_s": round(float(feat_times.get("Overhang wall", 0.0)), 1),
            "gcode_audit": gcode_audit,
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
    seam_away_overhangs: bool = True,
    embed_wall_infill: bool = None,
) -> dict:
    if isinstance(input_files, (str, Path)):
        in_paths = [Path(input_files).resolve()]
    else:
        in_paths = [Path(f).resolve() for f in input_files]

    for p in in_paths:
        if not p.exists():
            raise FileNotFoundError(f"Input file not found: {p}")

    primary_in = in_paths[0]
    model_name = primary_in.stem
    if output_filename is None:
        output_filename = f"{model_name}.3mf"

    out_req = Path(output_filename)
    if out_req.is_absolute():
        out_3mf = out_req.resolve()
        work_out_dir = out_3mf.parent
        renders_dir = work_out_dir / "renders"
    else:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out_3mf = (OUTPUT_DIR / output_filename).resolve()
        work_out_dir = out_3mf.parent
        renders_dir = OUTPUT_DIR / "renders"
    work_out_dir.mkdir(parents=True, exist_ok=True)
    model_name = out_3mf.stem

    print(f"\n=======================================================")
    print(f"[*] MASTER BAMBU STUDIO SLICER: '{output_filename}'")
    print(f"=======================================================")

    # 1. DFM & Cavity Audit + Smooth Tessellation (<=245k faces) + Cavity-Safe Surgical Healing
    prepared_inputs = []
    temp_files = []
    primary_dfm = None
    primary_mesh = None

    for idx, p in enumerate(in_paths):
        is_step = p.suffix.lower() in [".step", ".stp"]
        audit_target = p
        if is_step:
            from build123d import import_step, export_stl
            from OCP.BRepTools import BRepTools
            import trimesh as _tm
            shape = import_step(str(p))
            tmp_stl = work_out_dir / f"{p.stem}_brep_{idx}_temp.stl"
            for lin_tol, ang_tol in ((0.002, 0.025), (0.005, 0.045), (0.012, 0.10)):
                BRepTools.Clean_s(shape.wrapped)
                export_stl(shape, str(tmp_stl), tolerance=lin_tol, angular_tolerance=ang_tol)
                if len(_tm.load(str(tmp_stl), force="mesh").faces) <= 245000:
                    break
            audit_target = tmp_stl
            temp_files.append(tmp_stl)

        dfm_rep, m_obj = run_dfm_audit(str(audit_target), nozzle_mm=nozzle_mm)
        if idx == 0:
            primary_dfm = dfm_rep
            primary_mesh = m_obj

        if dfm_rep["cavities"]["plugged_cavity_detected"] and not allow_plugged_cavity:
            for tf in temp_files:
                tf.unlink(missing_ok=True)
            raise RuntimeError(
                f"BLOCKED BY DFM AUDIT: Plugged internal cavity detected in '{p.name}' at Z={dfm_rep['cavities']['plugged_z_ranges_mm']} mm! "
                "Fix boolean order ('Keep-Out Cavity Subtracted Last') or pass --allow-plugged if intentional."
            )

        work_path = audit_target if is_step else p
        if not is_step and (not dfm_rep["is_watertight"] or dfm_rep["topology"]["overlapping_unmerged_shells"]):
            print(f"[*] Healing mesh topology safely via Blender Surgical Heal (cavity-preserving): {p.name}")
            from blender_mesh_tools import surgical_heal
            healed_tmp = work_out_dir / f"{p.stem}_healed_temp.stl"
            surgical_heal(str(p), str(healed_tmp))
            work_path = healed_tmp
            temp_files.append(healed_tmp)
            dfm_rep, m_obj = run_dfm_audit(str(work_path), nozzle_mm=nozzle_mm)
            if idx == 0:
                primary_dfm = dfm_rep
                primary_mesh = m_obj

        prepared_inputs.append((work_path, is_step))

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
        mode_key = "PRECISION_FIT" if primary_dfm["cavities"]["has_internal_cavity"] else "MECHANICAL_STRENGTH"

    # Query Live AMS Slots BEFORE resolving filaments if --ams-slot or --ams-slots is provided
    requested_slots = ams_slots if ams_slots else ([ams_slot] if ams_slot else [])
    ams_slot_map = {}
    if requested_slots:
        try:
            from bambu_p1s_client import BambuP1SClient
            client = BambuP1SClient()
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

    primary_ams = ams_slot_map.get(requested_slots[0]) if requested_slots else None
    primary_ledger = spool_ledger.get_slot(requested_slots[0]) if (spool_ledger and requested_slots) else None
    if material_name == "auto":
        if primary_ledger and primary_ledger.get("profile"):
            material_name = primary_ledger["profile"]
            print(f"[*] Spool Ledger Auto-Profile (Slot {requested_slots[0]}): '{material_name}'")
        elif primary_ams and "PLA" in primary_ams["material"].upper():
            material_name = "bambu_pla_basic"
        else:
            material_name = "black_petg_hf_calibrated"
    elif primary_ams:
        if "PETG" in primary_ams["material"].upper() and "pla" in material_name.lower():
            material_name = primary_ledger["profile"] if (primary_ledger and "petg" in str(primary_ledger.get("profile", "")).lower()) else "black_petg_hf_calibrated"
        elif "PLA" in primary_ams["material"].upper() and "petg" in material_name.lower():
            material_name = primary_ledger["profile"] if (primary_ledger and "pla" in str(primary_ledger.get("profile", "")).lower()) else "bambu_pla_basic"

    slicing_plan = resolve_slicing_parameters(mode_key, material_name, primary_mesh, primary_dfm, nozzle_mm=nozzle_mm)
    if quality:
        slicing_plan["layer_height"] = str(quality)
        slicing_plan["initial_layer_height"] = "0.16" if float(quality) <= 0.10 else ("0.30" if nozzle_mm > 0.5 else "0.20")
    if supports_policy == "on" or dual_support_interface:
        slicing_plan["enable_support"] = 1
    elif supports_policy == "off":
        slicing_plan["enable_support"] = 0

    # 3. Smart Auto-Orientation
    package_inputs = []
    orient_info = {}
    orient_mode = "aesthetic" if mode_key == "AESTHETIC_HQ" else "mechanical"

    for idx, (wp, is_step) in enumerate(prepared_inputs):
        if enable_auto_orient and not is_step:
            tmp_or = work_out_dir / f"{wp.stem}_orient_{idx}_temp.stl"
            _, o_res = auto_orient_and_save(str(wp), str(tmp_or), mode=orient_mode, lock_z_axis=lock_z_axis)
            temp_files.append(tmp_or)
            package_inputs.append(str(tmp_or))
            if idx == 0:
                orient_info = {k: v for k, v in o_res.items() if k != "mesh"}
                primary_dfm, primary_mesh = run_dfm_audit(str(tmp_or), nozzle_mm=nozzle_mm)
                slicing_plan = resolve_slicing_parameters(mode_key, material_name, primary_mesh, primary_dfm, nozzle_mm=nozzle_mm)
                if quality:
                    slicing_plan["layer_height"] = str(quality)
                    slicing_plan["initial_layer_height"] = "0.16" if float(quality) <= 0.10 else ("0.30" if nozzle_mm > 0.5 else "0.20")
                if supports_policy == "on" or dual_support_interface:
                    slicing_plan["enable_support"] = 1
                elif supports_policy == "off":
                    slicing_plan["enable_support"] = 0
        else:
            package_inputs.append(str(wp))

    print(f"[*] Engineering Mode:     {slicing_plan['mode_title']}")
    print(f"[*] Filament / Nozzle:    {material_name} | {nozzle_mm:.1f} mm nozzle")
    print(f"[*] Layer / Walls:        {slicing_plan['layer_height']} mm | {slicing_plan['wall_loops']} walls | {slicing_plan['infill_density']} {slicing_plan['infill_pattern']}")
    print(f"[*] Supports / Brim:      Supports={'ON' if slicing_plan['enable_support'] else 'OFF (Self-Supporting)'} | Brim={slicing_plan['brim_type']}")
    for note in slicing_plan["adaptive_notes"]:
        print(f"    - {note}")

    # 4. Build Schema-Safe Calibrated P1S Config (Single or Multi-Slot AMS / Dual Breakaway)
    base_p1s_cfg = load_base_p1s_config()
    cfg = dict(base_p1s_cfg)
    proc_diff = set()
    fil_diff = set()
    mach_diff = set()

    base_fsg = cfg.get("filament_start_gcode", ["; filament start gcode"])
    base_fsg_str = base_fsg[0] if isinstance(base_fsg, list) and base_fsg else str(base_fsg)

    slot_metas = [_resolve_filament_meta(material_name, nozzle_mm, primary_ams, base_fsg_str)]
    object_extruders = None

    if dual_support_interface:
        # Slot 2: Incompatible breakaway support-interface material (PLA for PETG, PETG for PLA)
        iface_mat = interface_material or ("bambu_pla_basic" if slot_metas[0]["is_petg"] else "black_petg_hf_calibrated")
        iface_ams = ams_slot_map.get(requested_slots[1]) if len(requested_slots) > 1 else None
        slot_metas.append(_resolve_filament_meta(iface_mat, nozzle_mm, iface_ams, base_fsg_str))
        print(f"[*] Dual Breakaway Interface: Part={slot_metas[0]['mat_type']} (Slot 1) | Interface={slot_metas[1]['mat_type']} (Slot 2, flush=750 mm³)")
    elif len(requested_slots) > 1:
        for s_idx in requested_slots[1:]:
            s_ams = ams_slot_map.get(s_idx)
            s_led = spool_ledger.get_slot(s_idx) if spool_ledger else None
            s_mat = material_name
            if s_led and s_led.get("profile"):
                s_mat = s_led["profile"]
            elif s_ams:
                if "PETG" in s_ams["material"].upper():
                    s_mat = "black_petg_hf_calibrated"
                elif "PLA" in s_ams["material"].upper():
                    s_mat = "bambu_pla_basic"
            slot_metas.append(_resolve_filament_meta(s_mat, nozzle_mm, s_ams, base_fsg_str))
        object_extruders = [min(i + 1, len(slot_metas)) for i in range(len(package_inputs))]

    max_swap_slot = max([int(s) for _, s in (color_swaps or [])] or [1])
    while len(slot_metas) < max_swap_slot:
        extra_meta = _resolve_filament_meta(material_name, nozzle_mm, None, base_fsg_str)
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

    # Machine, Cutter Exclusion Zone (0..18 x 0..28 mm) & Arc Fitting
    cfg["bed_exclude_area"] = ["0x0", "18x0", "18x28", "0x28"]
    set_bambu_cfg(cfg, "printer_model", "Bambu Lab P1S")
    set_bambu_cfg(cfg, "printer_structure", "corexy")
    set_bambu_cfg(cfg, "curr_bed_type", "Textured PEI Plate")
    set_bambu_cfg(cfg, "exclude_object", "1", proc_diff)
    set_bambu_cfg(cfg, "enable_arc_fitting", "0" if brick_layers else "1", proc_diff)
    set_bambu_cfg(cfg, "resolution", "0.012", proc_diff)
    if print_sequence == "by-object":
        set_bambu_cfg(cfg, "print_sequence", "by object", proc_diff)
        if len(package_inputs) > 1 and primary_mesh is not None and primary_mesh.extents[2] > 34.0:
            print(
                f"    [!] Warning: print_sequence='by-object' with part height {primary_mesh.extents[2]:.1f} mm "
                "(> 34 mm P1S X-rod clearance) — verify object spacing!"
            )
    else:
        set_bambu_cfg(cfg, "print_sequence", "by layer", proc_diff)

    if is_02 or is_06 or is_08:
        default_proc = {"0.2": "0.10mm Standard @BBL X1C 0.2 nozzle", "0.6": "0.24mm Standard @BBL X1C 0.6 nozzle", "0.8": "0.32mm Standard @BBL X1C 0.8 nozzle"}[nz_key]
        proc_id = str(nz_cfg.get("process_settings_id", default_proc))
        printer_id = f"Bambu Lab P1S {nz_key} nozzle"
        set_bambu_cfg(cfg, "printer_settings_id", printer_id)
        set_bambu_cfg(cfg, "printer_variant", nz_key)
        set_bambu_cfg(cfg, "nozzle_diameter", nz_key)
        set_bambu_cfg(cfg, "retraction_length", "0.4" if is_02 else ("1.4" if is_06 else "0.8"))
        set_bambu_cfg(cfg, "max_layer_height", str(nz_cfg.get("max_layer_height_mm", "0.14" if is_02 else ("0.42" if is_06 else "0.56"))))
        set_bambu_cfg(cfg, "min_layer_height", str(nz_cfg.get("min_layer_height_mm", "0.06" if is_02 else ("0.12" if is_06 else "0.16"))))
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
        if abs(lh_val - 0.08) < 0.01:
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
        for lw_key in [
            "line_width", "outer_wall_line_width", "inner_wall_line_width",
            "internal_solid_infill_line_width", "sparse_infill_line_width",
            "top_surface_line_width", "support_line_width",
            "skeleton_infill_line_width", "skin_infill_line_width",
        ]:
            set_bambu_cfg(cfg, lw_key, "0.42", proc_diff)
        if "top_surface_line_width_mm" in nz_cfg:
            set_bambu_cfg(cfg, "top_surface_line_width", str(nz_cfg["top_surface_line_width_mm"]), proc_diff)
        set_bambu_cfg(cfg, "initial_layer_line_width", "0.50", proc_diff)
        if is_petg:
            set_bambu_cfg(cfg, "initial_layer_speed", str(speeds_cfg.get("first_layer", 35)), proc_diff)
            set_bambu_cfg(cfg, "initial_layer_infill_speed", str(speeds_cfg.get("first_layer_infill", 45)), proc_diff)

    if nz_cfg or is_06:
        set_bambu_cfg(cfg, "top_surface_pattern", str(nz_cfg.get("top_surface_pattern", "monotonic")), proc_diff)
        set_bambu_cfg(cfg, "infill_wall_overlap", str(nz_cfg.get("infill_wall_overlap", "25%")), proc_diff)
        set_bambu_cfg(cfg, "top_solid_infill_flow_ratio", str(nz_cfg.get("top_solid_infill_flow_ratio", "0.99" if is_06 else "0.97")), proc_diff)
        rbw = str(nz_cfg.get("retract_before_wipe", "70%" if is_06 else "0%"))
        set_bambu_cfg(cfg, "retract_before_wipe", [rbw, rbw], proc_diff)
        set_bambu_cfg(cfg, "filament_retract_before_wipe", [rbw, rbw], fil_diff)
        sm_t = str(nz_cfg.get("small_perimeter_threshold_mm", "6.5"))
        sm_s = str(nz_cfg.get("small_perimeter_speed", "40%"))
        set_bambu_cfg(cfg, "small_perimeter_threshold", [sm_t, sm_t], proc_diff)
        set_bambu_cfg(cfg, "small_perimeter_speed", [sm_s, sm_s], proc_diff)
        o2 = str(nz_cfg.get("overhang_2_4_speed", "30"))
        o3 = str(nz_cfg.get("overhang_3_4_speed", "15"))
        o4 = str(nz_cfg.get("overhang_4_4_speed", "10"))
        set_bambu_cfg(cfg, "overhang_2_4_speed", [o2, o2], proc_diff)
        set_bambu_cfg(cfg, "overhang_3_4_speed", [o3, o3], proc_diff)
        set_bambu_cfg(cfg, "overhang_4_4_speed", [o4, o4], proc_diff)
        set_bambu_cfg(cfg, "seam_gap", str(nz_cfg.get("seam_gap", "10%")), proc_diff)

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
    set_bambu_cfg(cfg, "wall_generator", "classic" if brick_layers else slicing_plan["wall_generator"], proc_diff)
    set_bambu_cfg(cfg, "precise_outer_wall", slicing_plan["precise_outer_wall"], proc_diff)
    set_bambu_cfg(cfg, "reduce_crossing_wall", slicing_plan["reduce_crossing_wall"], proc_diff)

    if scarf_seam != "off":
        set_bambu_cfg(cfg, "has_scarf_joint_seam", "1", proc_diff)
        set_bambu_cfg(cfg, "seam_slope_type", scarf_seam, proc_diff)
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
        iron_map = {"top": "top", "topmost": "topmost", "all": "all solid"}
        set_bambu_cfg(cfg, "ironing_type", iron_map.get(ironing, "topmost"), proc_diff)
        set_bambu_cfg(cfg, "ironing_pattern", "rectilinear", proc_diff)
        set_bambu_cfg(cfg, "ironing_speed", "30", proc_diff)
        set_bambu_cfg(cfg, "ironing_spacing", "0.15", proc_diff)
        set_bambu_cfg(cfg, "ironing_inset", "0.21", proc_diff)
        set_bambu_cfg(cfg, "ironing_flow", "18%" if is_petg else "20%", proc_diff)

    if fuzzy_skin != "none":
        set_bambu_cfg(cfg, "fuzzy_skin", fuzzy_skin, proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_point_distance", str(fuzzy_dist), proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_thickness", str(fuzzy_thick), proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_noise_type", str(fuzzy_noise or "classic"), proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_scale", str(fuzzy_scale), proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_octaves", str(int(fuzzy_octaves)), proc_diff)
        set_bambu_cfg(cfg, "fuzzy_skin_persistence", str(fuzzy_persistence), proc_diff)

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
    set_bambu_cfg(cfg, "outer_wall_speed", str(nz_cfg.get("outer_wall_speed", "90" if (is_06 and is_petg) else slicing_plan["outer_wall_speed"])), proc_diff)
    if "outer_wall_acceleration" in nz_cfg:
        set_bambu_cfg(cfg, "outer_wall_acceleration", str(nz_cfg["outer_wall_acceleration"]), proc_diff)
    set_bambu_cfg(cfg, "inner_wall_speed", str(nz_cfg.get("inner_wall_speed", slicing_plan["inner_wall_speed"])), proc_diff)
    set_bambu_cfg(cfg, "sparse_infill_speed", str(nz_cfg.get("sparse_infill_speed", "145" if is_06 else "240")), proc_diff)
    set_bambu_cfg(cfg, "internal_solid_infill_speed", str(nz_cfg.get("internal_solid_infill_speed", "85" if is_06 else "220")), proc_diff)
    set_bambu_cfg(cfg, "top_surface_speed", str(nz_cfg.get("top_surface_speed", "70" if is_06 else "120")), proc_diff)
    set_bambu_cfg(cfg, "bridge_speed", str(nz_cfg.get("bridge_speed", "20" if is_06 else slicing_plan["bridge_speed"])), proc_diff)
    set_bambu_cfg(cfg, "bridge_flow", str(nz_cfg.get("bridge_flow", "0.92" if is_06 else slicing_plan["bridge_flow"])), proc_diff)
    set_bambu_cfg(cfg, "sparse_infill_density", slicing_plan["infill_density"], proc_diff)
    set_bambu_cfg(cfg, "sparse_infill_pattern", slicing_plan["infill_pattern"], proc_diff)
    set_bambu_cfg(cfg, "seam_position", "back", proc_diff)
    set_bambu_cfg(cfg, "elefant_foot_compensation", slicing_plan["elefant_foot_compensation"], proc_diff)
    set_bambu_cfg(cfg, "z_hop", zhop_mm, proc_diff)
    set_bambu_cfg(cfg, "z_hop_types", zhop_proc_type, proc_diff)
    reduce_infill_val = str(ext_cfg.get("reduce_infill_retraction", 0))
    set_bambu_cfg(cfg, "reduce_infill_retraction", reduce_infill_val, proc_diff)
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

    # Optional Fast-Start / Low-Poop Start G-code, Quiet/Night Mode & Post-Print Chamber Venting
    if fast_start:
        cfg["machine_start_gcode"] = apply_fast_start_gcode(cfg.get("machine_start_gcode", ""))
        mach_diff.add("machine_start_gcode")
        print("[*] Fast-Start G-code enabled (skipped redundant mech sweep & trimmed flush purge)")
    elif low_poop_start:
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

    if pause_at_z:
        base_lcg = str(cfg.get("layer_change_gcode", ""))
        pause_blocks = []
        for pz in pause_at_z:
            k_layer = max(1, int(round((float(pz) - init_lh_val) / max(lh_val_cfg, 0.04))))
            pause_blocks.append(f"{{if layer_num == {k_layer}}}\nM400 U1 ; Pause at Z={float(pz):.2f}mm\n{{endif}}")
        set_bambu_cfg(cfg, "layer_change_gcode", base_lcg.rstrip() + "\n" + "\n".join(pause_blocks), proc_diff)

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
                b_path = work_out_dir / f"{model_name}_band_{b_idx}_temp.stl"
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

    # 5. Native Bambu Studio .3mf Packaging + Support-Aware 256x256 mm P1S Bed Arrangement
    print("[*] Packaging & arranging onto 256x256 mm Bambu Lab P1S PEI plate...")
    out_3mf.unlink(missing_ok=True)
    stage1_3mf = work_out_dir / f"{model_name}_stage1_temp.3mf"
    stage1_3mf.unlink(missing_ok=True)

    cmd_s1 = [str(BAMBU_STUDIO_PATH)]
    if assemble_parts:
        cmd_s1.append("--assemble")
    cmd_s1.extend(["--arrange", "1", "--export-3mf", str(stage1_3mf)] + package_inputs)
    try:
        subprocess.run(cmd_s1, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/F", "/IM", "bambu-studio.exe"], capture_output=True)

    if stage1_3mf.exists() and base_p1s_cfg:
        rewrite_3mf_project_settings(
            stage1_3mf, stage1_3mf, cfg, plater_name=plater_label,
            object_extruders=object_extruders, part_extruders=part_extruders,
            custom_gcode_xml=custom_gcode_xml,
        )
        cmd_s2 = [str(BAMBU_STUDIO_PATH), "--arrange", "1", "--export-3mf", str(out_3mf), str(stage1_3mf)]
        try:
            subprocess.run(cmd_s2, capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/IM", "bambu-studio.exe"], capture_output=True)
        if not out_3mf.exists():
            stage1_3mf.rename(out_3mf)
        else:
            stage1_3mf.unlink(missing_ok=True)
    elif stage1_3mf.exists():
        stage1_3mf.rename(out_3mf)
    else:
        import trimesh
        m = trimesh.load(package_inputs[0], force="mesh")
        m.export(str(out_3mf), file_type="3mf")

    rewrite_3mf_project_settings(
        out_3mf, out_3mf, cfg, plater_name=plater_label,
        object_extruders=object_extruders, part_extruders=part_extruders,
        custom_gcode_xml=custom_gcode_xml,
    )

    for tf in temp_files:
        tf.unlink(missing_ok=True)

    # 6. Real Post-Slice G-Code Verification + Deep G-Code Audit
    slice_verification = {"verified": False}
    if verify_slice:
        print("[*] Running headless Bambu Studio CLI slice verification (--slice 0)...")
        slice_verification = verify_slice_with_bambu_cli(out_3mf, is_petg=is_petg)
        if slice_verification.get("verified"):
            weight_g = slice_verification["exact_weight_g"]
            est_mins = slice_verification["exact_time_min"]
            warn_str = f" | WARNING: {slice_verification['warning_message']}" if slice_verification.get("warning_message") else ""
            ga = slice_verification.get("gcode_audit") or {}
            m900_str = f" | M900={ga.get('m900_pa_values')}" if ga.get("m900_pa_values") else ""
            swaps_str = f" | Swaps={ga.get('filament_swaps')}" if ga.get("filament_swaps") else ""
            print(
                f"[+] CLI Slice Verified OK: {weight_g} g | {est_mins} min | "
                f"Layer={slice_verification['sliced_layer_height']} mm | "
                f"Walls={slice_verification['sliced_wall_loops']} | "
                f"Infill={slice_verification['sliced_infill_pct']}%{m900_str}{swaps_str}{warn_str}"
            )
            for gw in ga.get("warnings", []):
                print(f"    [!] G-Code Warning: {gw}")
            for ge in ga.get("issues", []):
                print(f"    [X] G-Code Issue: {ge}")
        else:
            print(f"[!] CLI Slice note: {slice_verification.get('reason')} (using geometric estimate)")

    if not slice_verification.get("verified"):
        vol_cm3 = primary_mesh.volume / 1000.0 if primary_mesh.is_watertight else 30.0
        density = float(primary_meta["density_str"])
        weight_g = round(vol_cm3 * density * (0.35 + (slicing_plan["wall_loops"] * 0.05)), 1)
        est_mins = round((vol_cm3 * 1000.0 * 0.4 / float(primary_meta["vol_speed"])) / 60.0 + 8.0, 1)

    # 7. Render 6-View Studio & Cavity QA Sheet
    qa_res = render_multiview(str(out_3mf), str(renders_dir))

    print(f"\n[+] PRODUCTION-READY BAMBU P1S PROJECT:")
    print(f"    • Output .3mf:    {out_3mf}")
    print(f"    • Filament:       {filament['name']} (Bed {primary_meta['bed_temp']}°C / Nozzle {primary_meta['nozzle_other']}°C / Flow {primary_meta['flow_ratio']} / M900 K={primary_meta['pa_k']})")
    print(f"    • Process:        {proc_id} ({slicing_plan['wall_loops']} walls, {slicing_plan['infill_density']} {slicing_plan['infill_pattern']})")
    print(f"    • Supports/Brim:  Supports={'ON' if slicing_plan['enable_support'] else 'OFF'} (BuildPlateOnly={slicing_plan['support_on_build_plate_only']}) | Brim={slicing_plan['brim_type']}")
    print(f"    • Verified Usage: {weight_g} g | {est_mins} min ({'CLI G-code exact' if slice_verification.get('verified') else 'estimated'})")
    print(f"    • 6-View QA Card: {qa_res['sheet_path']}\n")

    return {
        "project_3mf": str(out_3mf),
        "qa_sheet": qa_res["sheet_path"],
        "dfm_report": primary_dfm,
        "slice_verification": slice_verification,
        "plan": slicing_plan,
        "material": filament["name"],
        "nozzle_mm": nozzle_mm,
        "weight_g": weight_g,
        "time_min": est_mins,
        "orient_info": orient_info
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
    parser.add_argument("--scarf-seam", choices=["off", "contour", "contour_and_hole"], default="off", help="Enable Bambu Scarf Joint seam")
    parser.add_argument("--ironing", choices=["off", "top", "topmost", "all"], default="off", help="Enable calibrated top-surface ironing")
    parser.add_argument("--fuzzy-skin", choices=["none", "outer", "all"], default="none", help="Enable fuzzy skin texture")
    parser.add_argument("--fuzzy-dist", type=float, default=0.8, help="Fuzzy skin point distance (mm)")
    parser.add_argument("--fuzzy-thick", type=float, default=0.3, help="Fuzzy skin displacement thickness (mm)")
    parser.add_argument(
        "--fuzzy-noise",
        choices=["classic", "perlin", "billow", "ridgedmulti", "voronoi", "ripple"],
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
    parser.add_argument("--no-seam-away-overhangs", dest="seam_away_overhangs", action="store_false", default=True, help="Allow Z-seams on overhang segments (default keeps seams away from overhangs)")
    parser.add_argument("--ams-eco", dest="ams_eco", action="store_true", default=True, help="Enable long retraction when cut (14mm), flush_into_infill, and 0.65 flush multiplier (default: on)")
    parser.add_argument("--no-ams-eco", dest="ams_eco", action="store_false", help="Disable AMS eco-flush / use stock 1.0 flush multiplier")
    parser.add_argument("--brick-layers", action="store_true", help="Prepare classic walls + disabled arc fitting for BrickLayers G-code post-processing")
    parser.add_argument("--assemble", action="store_true", help="Assemble multiple input meshes as sub-parts of one multi-extruder object")
    parser.add_argument("--fast-start", action="store_true", help="Use optimized fast-start machine G-code (skips redundant mech sweep & trims flush)")
    parser.add_argument("--no-low-poop", dest="low_poop_start", action="store_false", default=True, help="Keep stock 100mm startup poop purge")
    parser.add_argument("--quiet", action="store_true", help="Enable Night/Quiet mode (reduced travel/accelerations & exhaust fan <= 30%%)")
    parser.add_argument("--vent-after", type=int, default=0, help="Post-print chamber exhaust venting duration in seconds (e.g. 180)")
    args = parser.parse_args()

    parsed_swaps = None
    if args.color_swap:
        parsed_swaps = []
        for item in args.color_swap:
            parts = str(item).split(":")
            if len(parts) != 2:
                raise ValueError(f"Invalid --color-swap format '{item}' (expected Z:SLOT, e.g. 1.2:2)")
            parsed_swaps.append((float(parts[0]), int(parts[1])))

    build_bambu_project(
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
    )


if __name__ == "__main__":
    main()
