"""
Shared Multi-Printer Hardware Registry (Bambu Lab P1S + Bambu Lab X2D)
----------------------------------------------------------------------
Single source of truth for build volumes, dual-nozzle print zones, keep-out areas,
thermal/flow ceilings, Bambu Studio 2.9.2 base config paths, and .env credential resolution.
"""

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    _ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if _ENV_PATH.exists():
        load_dotenv(dotenv_path=_ENV_PATH, override=False)
except ImportError:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "profiles"

PRINTER_ALIASES = {
    "p1s": "p1s",
    "bambu_p1s": "p1s",
    "bambu lab p1s": "p1s",
    "p1": "p1s",
    "x2d": "x2d",
    "bambu_x2d": "x2d",
    "bambu lab x2d": "x2d",
    "x2": "x2d",
}

PRINTER_SPECS: dict[str, dict] = {
    "p1s": {
        "key": "p1s",
        "display_name": "Bambu Lab P1S",
        "printer_model": "Bambu Lab P1S",
        "base_config_file": "bambu_p1s_04_base_config.json",
        "nozzle_count": 1,
        "extruder_types": ["Direct Drive"],
        "bed_x_mm": 256.0,
        "bed_y_mm": 256.0,
        "max_z_mm": 250.0,
        "nominal_z_mm": 256.0,
        "dual_bed_x_min_mm": 0.0,
        "dual_bed_x_mm": 256.0,
        "dual_max_z_mm": 250.0,
        "cutter_exclude_xy": (18.0, 28.0),
        "aux_only_strip_x_mm": 0.0,
        "bed_exclude_area": ["0x0", "18x0", "18x28", "0x28"],
        "has_chamber_heater": False,
        "max_chamber_temp_c": 0,
        "max_bed_temp_c": 100,
        "max_nozzle_temp_c": 300,
        "max_flow_mm3_s": 22.0,
        "dual_physical_nozzles": False,
        "dual_purge_mm3": 750,
        "has_onboard_ai_cam": False,
        "camera_transport": "tls_6000",
        "env_prefix": "BAMBU",
        "x_rod_clearance_mm": 34.0,
        "supported_nozzles": ("0.2", "0.4", "0.6", "0.8"),
        "default_process_by_nozzle": {
            "0.2": "0.10mm Standard @BBL X1C 0.2 nozzle",
            "0.4": "0.20mm Standard @BBL P1P",
            "0.6": "0.24mm Standard @BBL X1C 0.6 nozzle",
            "0.8": "0.32mm Standard @BBL X1C 0.8 nozzle",
        },
        "filament_id_by_family_nozzle": {
            ("PETG", "0.2"): ("Bambu PETG HF @BBL X1C 0.2 nozzle", "GFG02"),
            ("PETG", "0.4"): ("Bambu PETG HF @BBL P1S 0.4 nozzle", "GFG02"),
            ("PETG", "0.6"): ("Generic PETG HF @BBL P1S 0.6 nozzle", "GFSG96"),
            ("PETG", "0.8"): ("Bambu PETG HF @BBL X1C 0.8 nozzle", "GFG02"),
            ("PLA", "0.2"): ("Bambu PLA Basic @BBL X1C 0.2 nozzle", "GFA00"),
            ("PLA", "0.4"): ("Bambu PLA Basic @BBL P1S 0.4 nozzle", "GFA00"),
            ("PLA", "0.6"): ("Bambu PLA Basic @BBL P1S 0.6 nozzle", "GFA00"),
            ("PLA", "0.8"): ("Bambu PLA Basic @BBL X1C 0.8 nozzle", "GFA00"),
            ("ABS", "0.4"): ("Bambu ABS @BBL X1C", "GFB00"),
            ("ASA", "0.4"): ("Bambu ASA @BBL X1C", "GFB01"),
            ("TPU", "0.4"): ("Bambu TPU 95A HF @BBL X1C", "GFU01"),
        },
    },
    "x2d": {
        "key": "x2d",
        "display_name": "Bambu Lab X2D",
        "printer_model": "Bambu Lab X2D",
        "base_config_file": "bambu_x2d_04_base_config.json",
        "nozzle_count": 2,
        "extruder_types": ["Direct Drive", "Bowden"],
        "bed_x_mm": 256.0,
        "bed_y_mm": 256.0,
        "max_z_mm": 260.0,
        "nominal_z_mm": 261.0,
        "dual_bed_x_min_mm": 20.5,
        "dual_bed_x_mm": 235.5,
        "dual_max_z_mm": 256.0,
        "cutter_exclude_xy": None,
        "aux_only_strip_x_mm": 20.5,
        "bed_exclude_area": ["0x0"],
        "has_chamber_heater": True,
        "max_chamber_temp_c": 65,
        "max_bed_temp_c": 120,
        "max_nozzle_temp_c": 300,
        "max_flow_mm3_s": 40.0,
        "dual_physical_nozzles": True,
        "dual_purge_mm3": 0,
        "has_onboard_ai_cam": True,
        "camera_transport": "rtsps",
        "env_prefix": "BAMBU_X2D",
        "x_rod_clearance_mm": 32.8,
        "supported_nozzles": ("0.2", "0.4", "0.6", "0.8"),
        "default_process_by_nozzle": {
            "0.2": "0.10mm Standard @BBL X2D 0.2 nozzle",
            "0.4": "0.20mm Standard @BBL X2D",
            "0.6": "0.24mm Balanced Quality @BBL X2D 0.6 nozzle",
            "0.8": "0.32mm Balanced Quality @BBL X2D 0.8 nozzle",
        },
        "filament_id_by_family_nozzle": {
            ("PETG", "0.2"): ("Bambu PETG HF @BBL X2D 0.2 nozzle", "GFSG02"),
            ("PETG", "0.4"): ("Bambu PETG HF @BBL X2D 0.4 nozzle", "GFSG02"),
            ("PETG", "0.6"): ("Bambu PETG HF @BBL X2D", "GFSG02"),
            ("PETG", "0.8"): ("Bambu PETG HF @BBL X2D 0.8 nozzle", "GFSG02"),
            ("PLA", "0.2"): ("Bambu PLA Basic @BBL X2D 0.2 nozzle", "GFSA00"),
            ("PLA", "0.4"): ("Bambu PLA Basic @BBL X2D 0.4 nozzle", "GFSA00"),
            ("PLA", "0.6"): ("Bambu PLA Basic @BBL X2D 0.6 nozzle", "GFSA00"),
            ("PLA", "0.8"): ("Bambu PLA Basic @BBL X2D 0.8 nozzle", "GFSA00"),
            ("ABS", "0.4"): ("Bambu ABS @BBL X2D 0.4 nozzle", "GFSB00"),
            ("ABS", "0.6"): ("Bambu ABS @BBL X2D", "GFSB00"),
            ("ASA", "0.4"): ("Bambu ASA @BBL X2D 0.4 nozzle", "GFSB01"),
            ("ASA", "0.6"): ("Bambu ASA @BBL X2D", "GFSB01"),
            ("TPU", "0.4"): ("Bambu TPU 95A @BBL X2D", "GFSU01"),
            ("TPU", "0.6"): ("Bambu TPU 95A @BBL X2D", "GFSU01"),
        },
    },
}


def get_default_printer() -> str:
    raw = os.getenv("DEFAULT_PRINTER", "p1s").strip().lower()
    return PRINTER_ALIASES.get(raw, "p1s")


def normalize_printer_key(printer: str = None) -> str:
    if not printer:
        return get_default_printer()
    key = PRINTER_ALIASES.get(str(printer).strip().lower())
    if not key:
        raise ValueError(f"Unsupported printer '{printer}'. Choose one of: {sorted(PRINTER_SPECS.keys())}.")
    return key


def get_printer_spec(printer: str = None) -> dict:
    return dict(PRINTER_SPECS[normalize_printer_key(printer)])


def get_envelope(printer: str = None, dual_nozzle: bool = False) -> tuple[float, float, float]:
    """Returns usable (max_x_mm, max_y_mm, max_z_mm) for the printer and single/dual-nozzle mode."""
    spec = get_printer_spec(printer)
    if dual_nozzle and spec.get("dual_physical_nozzles"):
        return (spec["dual_bed_x_mm"], spec["bed_y_mm"], spec["dual_max_z_mm"])
    return (spec["bed_x_mm"], spec["bed_y_mm"], spec["max_z_mm"])


def get_base_config_path(printer: str = None) -> Path:
    spec = get_printer_spec(printer)
    return PROFILES_DIR / spec["base_config_file"]


def get_ledger_path(printer: str = None) -> Path:
    key = normalize_printer_key(printer)
    if key == "p1s":
        return PROFILES_DIR / "spools.json"
    return PROFILES_DIR / f"spools_{key}.json"


def resolve_printer_credentials(printer: str = None) -> tuple[str, str, str]:
    """Loads (ip, serial, access_code) from .env using BAMBU_* (p1s) or BAMBU_X2D_* (x2d)."""
    spec = get_printer_spec(printer)
    prefix = spec["env_prefix"]
    ip = os.getenv(f"{prefix}_IP", "").strip()
    serial = os.getenv(f"{prefix}_SERIAL", "").strip()
    code = os.getenv(f"{prefix}_ACCESS_CODE", "").strip()
    return ip, serial, code


def resolve_system_filament_id(printer: str, mat_family: str, nozzle_mm: float) -> tuple[str, str]:
    spec = get_printer_spec(printer)
    fam = str(mat_family or "PETG").upper()
    if "PETG" in fam:
        fam = "PETG"
    elif "PLA" in fam:
        fam = "PLA"
    elif "ASA" in fam:
        fam = "ASA"
    elif "ABS" in fam:
        fam = "ABS"
    elif "TPU" in fam:
        fam = "TPU"
    nz = f"{float(nozzle_mm):.1f}"
    table = spec["filament_id_by_family_nozzle"]
    if (fam, nz) in table:
        return table[(fam, nz)]
    if (fam, "0.4") in table:
        return table[(fam, "0.4")]
    return table[("PETG", "0.4")]
