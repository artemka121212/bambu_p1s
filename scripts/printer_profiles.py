"""
Bambu Lab P1S Hardware Registry
-------------------------------
Single source of truth for Bambu Lab P1S build volume, front-left 18x28 mm
cutter exclusion zone, thermal/flow limits, and Bambu Studio 2.9.2 system profile IDs.
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "profiles"

PRINTER_ALIASES = {
    "p1s": "p1s",
    "bambu_p1s": "p1s",
    "bambu lab p1s": "p1s",
    "p1": "p1s",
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
}


def get_default_printer() -> str:
    return "p1s"


def normalize_printer_key(printer: str = None) -> str:
    if not printer:
        return "p1s"
    key = PRINTER_ALIASES.get(str(printer).strip().lower())
    if not key:
        raise ValueError(f"Unsupported printer '{printer}'. Supported: ['p1s'].")
    return key


def get_printer_spec(printer: str = None) -> dict:
    return dict(PRINTER_SPECS[normalize_printer_key(printer)])


def get_envelope(printer: str = None, dual_nozzle: bool = False) -> tuple[float, float, float]:
    """Returns usable (max_x_mm, max_y_mm, max_z_mm) for Bambu Lab P1S."""
    spec = get_printer_spec(printer)
    return (spec["bed_x_mm"], spec["bed_y_mm"], spec["max_z_mm"])


def get_base_config_path(printer: str = None) -> Path:
    spec = get_printer_spec(printer)
    return PROFILES_DIR / spec["base_config_file"]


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
