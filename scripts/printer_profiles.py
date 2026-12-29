"""
Shared Multi-Printer Hardware Registry (Bambu Lab P1S + Bambu Lab X2D)
----------------------------------------------------------------------
Single source of truth for build volumes, dual-nozzle print zones, keep-out areas,
thermal/flow ceilings, Bambu Studio 2.9.2 base config paths, and .env credential resolution.
"""

import json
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


def _resolve_profiles_dir() -> Path:
    """Resolves immutable printer/filament profiles from checkout OR installed wheel package data (M11)."""
    local_dir = REPO_ROOT / "profiles"
    if local_dir.is_dir() and any(local_dir.glob("*.json")):
        return local_dir
    try:
        import importlib.resources as _ir
        pkg_dir = Path(str(_ir.files("bambu_p1s_3d_studio_profiles")))
        if pkg_dir.is_dir() and any(pkg_dir.glob("*.json")):
            return pkg_dir
    except Exception:
        pass
    return local_dir


PROFILES_DIR = _resolve_profiles_dir()


def _resolve_writable_ledger_dir() -> Path:
    """Keeps writable spool ledgers in repo profiles/ during checkout dev, or user/temp data dir when installed as wheel."""
    local_dir = REPO_ROOT / "profiles"
    if local_dir.is_dir() and any(local_dir.glob("*.json")):
        return local_dir
    env_dir = (os.getenv("BAMBU_STUDIO_DATA_DIR") or "").strip()
    if env_dir:
        user_dir = Path(env_dir)
    else:
        try:
            user_dir = Path.home() / ".bambu_p1s_3d_studio"
        except RuntimeError:
            import tempfile
            user_dir = Path(tempfile.gettempdir()) / "bambu_p1s_3d_studio"
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir


def get_writable_profiles_dir() -> Path:
    """Returns writable directory for user-calibrated presets (never writes inside installed wheel package! V07)."""
    local_dir = REPO_ROOT / "profiles"
    if local_dir.is_dir() and any(local_dir.glob("*.json")):
        return local_dir
    custom_dir = _resolve_writable_ledger_dir() / "profiles"
    custom_dir.mkdir(parents=True, exist_ok=True)
    return custom_dir


def iter_profile_search_dirs(override_dir: Path | None = None) -> list[Path]:
    """
    Lists filament profile search directories in strict highest-to-lowest precedence (V07/R4):
    1. Explicit caller override_dir (if distinct from packaged PROFILES_DIR, e.g. test monkeypatch)
    2. Writable user custom profiles dir (BAMBU_STUDIO_DATA_DIR/profiles or ~/.bambu_p1s_3d_studio/profiles)
    3. Packaged immutable PROFILES_DIR
    """
    dirs: list[Path] = []
    if override_dir is not None:
        ov = Path(override_dir)
        if ov != PROFILES_DIR and ov.is_dir():
            dirs.append(ov)

    local_dir = REPO_ROOT / "profiles"
    in_checkout = local_dir.is_dir() and any(local_dir.glob("*.json"))
    env_dir = (os.getenv("BAMBU_STUDIO_DATA_DIR") or "").strip()
    if env_dir:
        u_prof = Path(env_dir) / "profiles"
        if u_prof.is_dir() and u_prof not in dirs:
            dirs.append(u_prof)
    elif not in_checkout:
        try:
            u_prof = Path.home() / ".bambu_p1s_3d_studio" / "profiles"
        except RuntimeError:
            import tempfile
            u_prof = Path(tempfile.gettempdir()) / "bambu_p1s_3d_studio" / "profiles"
        if u_prof.is_dir() and u_prof not in dirs:
            dirs.append(u_prof)

    if PROFILES_DIR.is_dir() and PROFILES_DIR not in dirs:
        dirs.append(PROFILES_DIR)
    return dirs


def discover_filament_profiles(override_dir: Path | None = None) -> dict[str, Path]:
    """
    Shared filament profile resolver across builder, ledger, and calibration suite (R4).
    Maps lowercase stem, preset_id, and JSON aliases to the highest-precedence profile JSON path.
    User overrides take precedence over bundled presets for both stems and inherited aliases.
    """
    found: dict[str, Path] = {}
    for pdir in iter_profile_search_dirs(override_dir=override_dir):
        for p in sorted(pdir.glob("*.json")):
            stem = p.stem.lower()
            if "base_config" in stem or "spools" in stem or "print_history" in stem:
                continue
            eff_path = found.setdefault(stem, p)
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, dict):
                pid = str(data.get("preset_id", "")).strip().lower()
                if pid:
                    found.setdefault(pid, eff_path)
                for alias in data.get("aliases", []) or []:
                    a = str(alias).strip().lower()
                    if a:
                        found.setdefault(a, eff_path)
    return found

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
    base = _resolve_writable_ledger_dir()
    if key == "p1s":
        return base / "spools.json"
    return base / f"spools_{key}.json"


def resolve_printer_credentials(printer: str = None) -> tuple[str, str, str]:
    """Loads (ip, serial, access_code) from .env using BAMBU_* (p1s) or BAMBU_X2D_* (x2d)."""
    spec = get_printer_spec(printer)
    prefix = spec["env_prefix"]
    ip = os.getenv(f"{prefix}_IP", "").strip()
    serial = os.getenv(f"{prefix}_SERIAL", "").strip()
    code = os.getenv(f"{prefix}_ACCESS_CODE", "").strip()
    return ip, serial, code


def normalize_tls_fingerprint(raw: str | None) -> str:
    """Normalizes a SHA-256 TLS certificate fingerprint to 64 uppercase hex chars (or empty string)."""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if txt.lower().startswith("sha256:") or txt.lower().startswith("sha256="):
        txt = txt.split(":", 1)[1] if ":" in txt[:7] else txt.split("=", 1)[1]
    cleaned = "".join(ch for ch in txt if ch not in ": -_\t\r\n").upper()
    if len(cleaned) != 64 or any(ch not in "0123456789ABCDEF" for ch in cleaned):
        raise ValueError(
            f"Invalid TLS SHA-256 fingerprint {raw!r}: expected 64 hex characters "
            "(optional colon separators)."
        )
    return cleaned


def resolve_printer_tls_fingerprint(printer: str = None) -> str:
    """Loads pinned peer certificate SHA-256 fingerprint from BAMBU_TLS_FINGERPRINT / BAMBU_X2D_TLS_FINGERPRINT."""
    spec = get_printer_spec(printer)
    prefix = spec["env_prefix"]
    raw = os.getenv(f"{prefix}_TLS_FINGERPRINT", "").strip()
    return normalize_tls_fingerprint(raw) if raw else ""


def resolve_printer_ca_cert(printer: str = None) -> str:
    """Loads optional custom CA bundle path from BAMBU_CA_CERT / BAMBU_X2D_CA_CERT."""
    spec = get_printer_spec(printer)
    prefix = spec["env_prefix"]
    return os.getenv(f"{prefix}_CA_CERT", "").strip()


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
