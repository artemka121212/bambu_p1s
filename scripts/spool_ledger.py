"""
Local Spool Ledger & AMS Slot Mapper for Bambu Lab P1S
------------------------------------------------------
Tracks non-RFID spools (DeepLee, Elegoo, custom calibrated filaments) alongside RFID spools,
maps AMS slots (1..4, external) to calibrated profiles/*.json presets, deducts filament
consumption directly from sliced .gcode.3mf files (multi-extruder & multi-plate safe),
logs AMS 2 Pro drying timestamps, supports OpenTag3D JSON export/import, and provides
optional Spoolman REST synchronization via SPOOLMAN_URL.
"""

import argparse
import contextlib
import datetime
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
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
DEFAULT_LEDGER_PATH = PROFILES_DIR / "spools.json"
DEFAULT_HISTORY_PATH = PROFILES_DIR / "print_history.json"

from printer_profiles import get_ledger_path, normalize_printer_key

# Safe material-specific defaults when a profile does not specify drying/temps
_MATERIAL_DEFAULTS = {
    "PLA": {"density": 1.24, "nozzle": 215, "bed": 55, "dry_temp_c": 50, "dry_time_h": 4},
    "TPU": {"density": 1.21, "nozzle": 225, "bed": 50, "dry_temp_c": 55, "dry_time_h": 6},
    "PETG": {"density": 1.27, "nozzle": 240, "bed": 75, "dry_temp_c": 65, "dry_time_h": 6},
    "ABS": {"density": 1.04, "nozzle": 260, "bed": 95, "dry_temp_c": 65, "dry_time_h": 6},
    "ASA": {"density": 1.07, "nozzle": 260, "bed": 95, "dry_temp_c": 65, "dry_time_h": 6},
    "PA": {"density": 1.14, "nozzle": 280, "bed": 95, "dry_temp_c": 65, "dry_time_h": 8},
}


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextlib.contextmanager
def _file_lock(target_path: Path, timeout_s: float = 5.0):
    """Cross-platform advisory file lock using a companion .lock file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.with_name(target_path.name + ".lock")
    fh = open(lock_path, "a+b")
    locked = False
    deadline = time.monotonic() + timeout_s
    try:
        if os.name == "nt":
            import msvcrt
            # Ensure at least 1 byte exists to lock cleanly on Windows
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Could not acquire lock on {lock_path} within {timeout_s}s")
                    time.sleep(0.025)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Could not acquire lock on {lock_path} within {timeout_s}s")
                    time.sleep(0.025)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            fh.close()
        except OSError:
            pass


def _atomic_write_json(data: dict, path: Path) -> Path:
    """Atomically writes JSON using a unique temp file + flush + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def discover_available_profiles() -> dict[str, Path]:
    """Discovers all calibrated filament profiles in profiles/*.json (including aliases)."""
    found: dict[str, Path] = {}
    if not PROFILES_DIR.exists():
        return found
    for p in sorted(PROFILES_DIR.glob("*.json")):
        stem = p.stem.lower()
        if "base_config" in stem or "spools" in stem or "print_history" in stem:
            continue
        found[stem] = p
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                pid = str(data.get("preset_id", "")).strip().lower()
                if pid:
                    found[pid] = p
                for alias in data.get("aliases", []) or []:
                    a = str(alias).strip().lower()
                    if a:
                        found[a] = p
        except Exception:
            pass
    return found


def _load_ledger_unlocked(path: Path) -> dict:
    if not path.exists():
        return {
            "schema_version": 1,
            "updated_at": _now_iso(),
            "slots": {},
            "history": [],
        }
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception as exc:
        raise RuntimeError(
            f"Corrupt spool ledger JSON at {path}: {exc}. "
            "Refusing to overwrite; fix or restore from backup before modifying."
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
        raise RuntimeError(
            f"Invalid spool ledger schema at {path} (expected object with 'slots' dict). "
            "Refusing to overwrite."
        )
    if not isinstance(data.get("history"), list):
        data["history"] = []
    return data


def load_ledger(path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Loads profiles/spools.json or returns an initialized empty ledger if file does not exist.
    Raises RuntimeError if an existing file is corrupt so data is never silently wiped."""
    path = Path(path)
    return _load_ledger_unlocked(path)


def save_ledger(data: dict, path: Path = DEFAULT_LEDGER_PATH) -> Path:
    """Persists the spool ledger atomically to JSON under a file lock."""
    path = Path(path)
    with _file_lock(path):
        data["updated_at"] = _now_iso()
        return _atomic_write_json(data, path)


def normalize_slot_key(slot) -> str:
    s = str(slot).strip().lower()
    if s in ("ext", "external", "rear", "254"):
        return "external"
    if s in ("bowden", "aux", "nozzle2", "n2", "right", "253"):
        return "bowden"
    if s.isdigit() and 1 <= int(s) <= 4:
        return str(int(s))
    raise ValueError(f"Invalid slot '{slot}'. Expected 1..4, 'external', or 'bowden' (X2D rear Bowden nozzle).")


def _material_family(mat_str: str) -> str:
    up = str(mat_str or "").upper()
    for fam in ("PETG", "PLA", "TPU", "ABS", "ASA", "PA"):
        if fam in up:
            return fam
    return "PETG"


def _normalize_color_hex(color_val) -> str:
    if color_val is None:
        return "#000000"
    raw = str(color_val).strip().lstrip("#").upper()
    if not raw or raw in ("NONE", "NULL"):
        return "#000000"
    # Keep 6 hex chars (strip alpha suffix if 8 chars like 000000FF)
    clean = "".join(ch for ch in raw if ch in "0123456789ABCDEF")
    if len(clean) >= 6:
        return f"#{clean[:6]}"
    if len(clean) == 3:
        return "#" + "".join(c * 2 for c in clean)
    return "#000000"


def set_slot(
    slot,
    profile: str,
    weight_g: float = 1000.0,
    remaining_g: float = None,
    name: str = None,
    brand: str = None,
    color_hex: str = None,
    status: str = "loaded",
    notes: str = "",
    allow_custom: bool = False,
    preserve_dried: bool = True,
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """Assigns or updates a filament spool in the given AMS slot (1..4 or external)."""
    path = Path(path)
    slot_key = normalize_slot_key(slot)

    wt = float(weight_g)
    if wt <= 0.0:
        raise ValueError(f"weight_g must be > 0, got {weight_g}")
    rem = wt if remaining_g is None else float(remaining_g)
    if rem < 0.0:
        raise ValueError(f"remaining_g must be >= 0, got {remaining_g}")

    avail = discover_available_profiles()
    raw_q = str(profile).strip().lower()
    prof_query = raw_q.replace("-", "_").replace("+", "_plus").replace(" ", "_")
    prof_path = avail.get(raw_q) or avail.get(prof_query)
    prof_data = {}
    resolved_stem = prof_query
    if prof_path and prof_path.exists():
        resolved_stem = prof_path.stem
        try:
            prof_data = json.loads(prof_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(f"Failed to parse profile {prof_path}: {exc}") from exc
    elif not allow_custom:
        known = sorted({p.stem for p in avail.values()})
        raise ValueError(
            f"Unknown filament profile '{profile}'. Known profiles: {known}. "
            "Pass allow_custom=True / --allow-custom to register an uncalibrated spool."
        )

    status_norm = str(status or "loaded").strip().lower()
    if status_norm not in ("loaded", "unloaded", "staged", "reserve"):
        raise ValueError(f"Invalid status '{status}'. Expected 'loaded', 'unloaded', 'staged', or 'reserve'.")

    entry = {
        "slot": slot_key,
        "status": status_norm,
        "profile": resolved_stem,
        "name": name or prof_data.get("name", resolved_stem),
        "brand": brand or prof_data.get("vendor", "Unknown"),
        "material": prof_data.get("material", "Unknown"),
        "color_hex": _normalize_color_hex(color_hex if color_hex is not None else prof_data.get("color_hex")),
        "initial_weight_g": round(wt, 1),
        "remaining_g": round(rem, 1),
        "dried_at": None,
        "notes": notes,
        "updated_at": _now_iso(),
    }

    with _file_lock(path):
        ledger = _load_ledger_unlocked(path)
        prev = ledger["slots"].get(slot_key)
        # Preserve dried_at only when updating the same spool (same profile and not refilling with a heavier fresh spool)
        if (
            preserve_dried
            and isinstance(prev, dict)
            and prev.get("dried_at")
            and prev.get("profile") == resolved_stem
            and rem <= float(prev.get("remaining_g", 0.0)) + 1.0
        ):
            entry["dried_at"] = prev.get("dried_at")
        ledger["slots"][slot_key] = entry
        ledger["updated_at"] = _now_iso()
        _atomic_write_json(ledger, path)
    return entry


def get_slot(slot, path: Path = DEFAULT_LEDGER_PATH) -> dict | None:
    """Returns ledger entry for a 1-based AMS slot or 'external', or None if untracked."""
    try:
        slot_key = normalize_slot_key(slot)
    except ValueError:
        return None
    ledger = load_ledger(path)
    return ledger.get("slots", {}).get(slot_key)


def remove_slot(slot, path: Path = DEFAULT_LEDGER_PATH) -> bool:
    path = Path(path)
    slot_key = normalize_slot_key(slot)
    with _file_lock(path):
        ledger = _load_ledger_unlocked(path)
        if slot_key in ledger.get("slots", {}):
            del ledger["slots"][slot_key]
            ledger["updated_at"] = _now_iso()
            _atomic_write_json(ledger, path)
            return True
    return False


def deduct_grams(
    slot,
    grams: float,
    job_name: str = "manual",
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """Deducts consumed filament grams from a tracked slot and appends to print history."""
    path = Path(path)
    slot_key = normalize_slot_key(slot)
    grams_f = max(0.0, float(grams))
    with _file_lock(path):
        ledger = _load_ledger_unlocked(path)
        entry = ledger.get("slots", {}).get(slot_key)
        if not entry:
            raise KeyError(f"Slot {slot_key} is not registered in {path.name}.")

        before = float(entry.get("remaining_g", 0.0))
        after = round(max(0.0, before - grams_f), 1)
        entry["remaining_g"] = after
        entry["updated_at"] = _now_iso()
        ledger.setdefault("history", []).append({
            "ts": _now_iso(),
            "slot": slot_key,
            "profile": entry.get("profile"),
            "job": job_name,
            "used_g": round(grams_f, 2),
            "remaining_g": after,
        })
        if len(ledger["history"]) > 200:
            ledger["history"] = ledger["history"][-200:]
        ledger["updated_at"] = _now_iso()
        _atomic_write_json(ledger, path)
    return {"slot": slot_key, "before_g": before, "used_g": round(grams_f, 2), "remaining_g": after}


def mark_dried(
    slots: list = None,
    temp_c: int = 65,
    hours: int = 6,
    path: Path = DEFAULT_LEDGER_PATH,
) -> list[str]:
    """Stamps dried_at timestamp onto specified AMS slots (or all tracked AMS 1..4 slots)."""
    path = Path(path)
    with _file_lock(path):
        ledger = _load_ledger_unlocked(path)
        target_keys = (
            [normalize_slot_key(s) for s in slots]
            if slots
            else [k for k in ("1", "2", "3", "4") if k in ledger.get("slots", {})]
        )
        updated = []
        ts = _now_iso()
        for k in target_keys:
            if k in ledger.get("slots", {}):
                ledger["slots"][k]["dried_at"] = f"{ts} ({temp_c}C/{hours}h)"
                ledger["slots"][k]["updated_at"] = ts
                updated.append(k)
        if updated:
            ledger["updated_at"] = ts
            _atomic_write_json(ledger, path)
    return updated


def _parse_plate_filaments(plate_elem: ET.Element) -> list[dict]:
    """Extracts per-filament entries preserving 0-based extruder index BEFORE filtering zero-gram rows."""
    out = []
    for raw_idx, fil in enumerate(plate_elem.findall("filament")):
        try:
            used_g = float(fil.attrib.get("used_g", 0.0))
        except (ValueError, TypeError):
            used_g = 0.0
        raw_id = fil.attrib.get("id")
        try:
            fid = int(raw_id) if raw_id is not None and str(raw_id).strip() != "" else (raw_idx + 1)
        except ValueError:
            fid = raw_idx + 1
        ext_idx = max(0, fid - 1) if fid >= 1 else raw_idx
        out.append({
            "id": fid,
            "extruder_idx": ext_idx,
            "type": fil.attrib.get("type", "Unknown"),
            "color": fil.attrib.get("color", ""),
            "used_g": round(max(0.0, used_g), 2),
        })
    return out


def _select_plate_element(root: ET.Element, plate_index: int) -> ET.Element:
    plates = root.findall("plate")
    if not plates:
        raise ValueError("slice_info.config contains no <plate> entries.")
    for pl in plates:
        for md in pl.findall("metadata"):
            if md.attrib.get("key") == "index" and md.attrib.get("value") == str(plate_index):
                return pl
    if len(plates) == 1 and int(plate_index) == 1:
        return plates[0]
    avail = []
    for pl in plates:
        idx_v = next((md.attrib.get("value") for md in pl.findall("metadata") if md.attrib.get("key") == "index"), "?")
        avail.append(idx_v)
    raise ValueError(f"Plate index {plate_index} not found in slice_info.config (available plates: {avail}).")


def deduct_from_3mf(
    path_to_3mf: str,
    ams_mapping: list[int] = None,
    plate_index: int = 1,
    scale_factor: float = 1.0,
    path: Path = DEFAULT_LEDGER_PATH,
) -> list[dict]:
    """
    Reads filament used_g per extruder from a sliced .gcode.3mf and deducts mapped ledger slots
    atomically in a single save, preserving exact extruder-to-AMS-slot alignment even when
    earlier extruders use 0 g.
    """
    path = Path(path)
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF not found: {src}")
    scale = max(0.0, min(1.0, float(scale_factor)))

    with zipfile.ZipFile(src, "r") as zf:
        if "Metadata/slice_info.config" not in zf.namelist():
            raise ValueError(f"{src.name} does not contain Metadata/slice_info.config (not sliced).")
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        target = _select_plate_element(root, plate_index)
        all_fils = _parse_plate_filaments(target)

    used_fils = [f for f in all_fils if f["used_g"] > 0.0]
    max_ext = max((f["extruder_idx"] for f in all_fils), default=0)
    mapping = list(ams_mapping) if ams_mapping is not None else list(range(max_ext + 1))

    results = []
    job_label = src.name if scale >= 0.999 else f"{src.name} ({int(round(scale * 100))}%)"

    with _file_lock(path):
        ledger = _load_ledger_unlocked(path)
        slots_dict = ledger.get("slots", {})
        mutated = False
        ts = _now_iso()

        for fil in used_fils:
            ext_idx = fil["extruder_idx"]
            eff_g = round(fil["used_g"] * scale, 2)
            if ext_idx >= len(mapping):
                results.append({
                    "extruder_idx": ext_idx,
                    "slot": None,
                    "skipped": True,
                    "reason": f"ams_mapping (len={len(mapping)}) does not cover extruder index {ext_idx}",
                    "used_g": eff_g,
                })
                continue
            slot_0 = int(mapping[ext_idx])
            if slot_0 < 0 or (slot_0 > 3 and slot_0 not in (253, 254)):
                results.append({
                    "extruder_idx": ext_idx,
                    "slot": str(slot_0),
                    "skipped": True,
                    "reason": f"Unmapped or invalid AMS slot index ({slot_0})",
                    "used_g": eff_g,
                })
                continue
            slot_key = "external" if slot_0 == 254 else ("bowden" if slot_0 == 253 else str(slot_0 + 1))
            entry = slots_dict.get(slot_key)
            if entry is not None:
                before = float(entry.get("remaining_g", 0.0))
                after = round(max(0.0, before - eff_g), 1)
                entry["remaining_g"] = after
                entry["updated_at"] = ts
                ledger.setdefault("history", []).append({
                    "ts": ts,
                    "slot": slot_key,
                    "profile": entry.get("profile"),
                    "job": job_label,
                    "used_g": eff_g,
                    "remaining_g": after,
                })
                mutated = True
                results.append({
                    "extruder_idx": ext_idx,
                    "slot": slot_key,
                    "before_g": before,
                    "used_g": eff_g,
                    "remaining_g": after,
                })
            else:
                results.append({
                    "extruder_idx": ext_idx,
                    "slot": slot_key,
                    "skipped": True,
                    "reason": "Slot not tracked in ledger",
                    "used_g": eff_g,
                })

        if mutated:
            if len(ledger["history"]) > 200:
                ledger["history"] = ledger["history"][-200:]
            ledger["updated_at"] = ts
            _atomic_write_json(ledger, path)

    return results


def _load_print_history_unlocked(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": 1, "updated_at": _now_iso(), "jobs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(
            f"Corrupt print history JSON at {path}: {exc}. Refusing to overwrite."
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise RuntimeError(f"Invalid print history schema at {path}. Refusing to overwrite.")
    return data


def load_print_history(path: Path = DEFAULT_HISTORY_PATH) -> dict:
    """Loads local print journal (profiles/print_history.json). Raises on corrupt JSON."""
    return _load_print_history_unlocked(Path(path))


def record_print_job(
    job_name: str,
    status: str,
    progress_pct: int = 100,
    duration_min: float = 0.0,
    used_g: float = 0.0,
    hms_codes: list[str] = None,
    first_layer_snapshot: str = None,
    spaghetti_max_score: float = 0.0,
    notes: str = "",
    path: Path = DEFAULT_HISTORY_PATH,
) -> dict:
    """Appends a completed/failed print job summary to the local print history journal."""
    path = Path(path)
    rec = {
        "ts": _now_iso(),
        "job": str(job_name or "unknown"),
        "status": str(status or "UNKNOWN").upper(),
        "progress_pct": int(max(0, min(100, int(progress_pct or 0)))),
        "duration_min": round(max(0.0, float(duration_min or 0.0)), 1),
        "used_g": round(max(0.0, float(used_g or 0.0)), 2),
        "hms_codes": list(hms_codes or []),
        "first_layer_snapshot": first_layer_snapshot,
        "spaghetti_max_score": round(float(spaghetti_max_score or 0.0), 3),
        "notes": str(notes or ""),
    }
    with _file_lock(path):
        hist = _load_print_history_unlocked(path)
        hist["jobs"].append(rec)
        if len(hist["jobs"]) > 500:
            hist["jobs"] = hist["jobs"][-500:]
        hist["updated_at"] = _now_iso()
        _atomic_write_json(hist, path)
    return rec


def export_opentag3d(slot, path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Exports a tracked spool slot as OpenTag3D-style JSON with safe material-aware drying defaults."""
    entry = get_slot(slot, path=path)
    if not entry:
        raise KeyError(f"Slot {slot} is not registered in {Path(path).name}.")
    avail = discover_available_profiles()
    prof_path = avail.get(str(entry.get("profile", "")).lower())
    prof = json.loads(prof_path.read_text(encoding="utf-8")) if (prof_path and prof_path.exists()) else {}
    temps = prof.get("temperatures", {})
    dry = prof.get("drying_recommended", {})

    base_mat = str(entry.get("material") or prof.get("material") or "PETG")
    fam = _material_family(base_mat)
    mat_def = _MATERIAL_DEFAULTS.get(fam, _MATERIAL_DEFAULTS["PETG"])

    color_hex = _normalize_color_hex(entry.get("color_hex"))
    return {
        "schema": "opentag3d-v1",
        "format_note": "JSON representation for studio tooling (not raw binary NDEF)",
        "material_name": entry.get("name", entry.get("profile")),
        "base_material": base_mat,
        "manufacturer": entry.get("brand", "Unknown"),
        "color_hex": color_hex,
        "diameter_mm": 1.75,
        "density_g_cm3": float(prof.get("density_g_cm3", mat_def["density"])),
        "net_weight_g": float(entry.get("initial_weight_g", 1000.0)),
        "remaining_weight_g": float(entry.get("remaining_g", 0.0)),
        "print_temp_c": int(temps.get("nozzle_other_layers", mat_def["nozzle"])),
        "bed_temp_c": int(temps.get("bed_textured_pei", mat_def["bed"])),
        "dry_temp_c": int(dry.get("temp_c", mat_def["dry_temp_c"])),
        "dry_time_h": int(dry.get("hours", mat_def["dry_time_h"])),
        "studio_profile": entry.get("profile"),
    }


def import_opentag3d(slot, payload: dict, status: str = "loaded", path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Registers or updates a spool slot from an OpenTag3D JSON payload."""
    profile_hint = payload.get("studio_profile") or payload.get("base_material") or "deeplee_petg_rapid"
    avail = discover_available_profiles()
    norm_q = str(profile_hint).strip().lower().replace("-", "_").replace("+", "_plus").replace(" ", "_")
    allow_custom = norm_q not in avail and str(profile_hint).strip().lower() not in avail
    return set_slot(
        slot=slot,
        profile=str(profile_hint),
        weight_g=float(payload.get("net_weight_g", 1000.0)),
        remaining_g=float(payload.get("remaining_weight_g", payload.get("net_weight_g", 1000.0))),
        name=payload.get("material_name"),
        brand=payload.get("manufacturer"),
        color_hex=payload.get("color_hex"),
        status=status,
        notes=f"Imported from OpenTag3D ({payload.get('schema', 'v1')})",
        allow_custom=allow_custom,
        preserve_dried=False,
        path=path,
    )


def read_3mf_used_grams(path_to_3mf: str, plate_index: int = 1) -> list[dict]:
    """Extracts per-filament used_g (>0) from a specific plate in a sliced .gcode.3mf archive."""
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF not found: {src}")
    with zipfile.ZipFile(src, "r") as zf:
        if "Metadata/slice_info.config" not in zf.namelist():
            raise ValueError(f"{src.name} does not contain Metadata/slice_info.config (not sliced).")
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        target = _select_plate_element(root, plate_index)
        fils = _parse_plate_filaments(target)
    return [f for f in fils if f["used_g"] > 0.0]


def read_3mf_all_plates_used_grams(path_to_3mf: str) -> list[dict]:
    """Extracts per-plate filament consumption for ALL plates in a sliced .gcode.3mf archive."""
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF not found: {src}")
    results = []
    with zipfile.ZipFile(src, "r") as zf:
        if "Metadata/slice_info.config" not in zf.namelist():
            raise ValueError(f"{src.name} does not contain Metadata/slice_info.config (not sliced).")
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        plates = root.findall("plate")
        for idx, pl in enumerate(plates, start=1):
            p_idx = idx
            for md in pl.findall("metadata"):
                if md.attrib.get("key") == "index":
                    try:
                        p_idx = int(md.attrib.get("value", idx))
                    except ValueError:
                        p_idx = idx
                    break
            fils = [f for f in _parse_plate_filaments(pl) if f["used_g"] > 0.0]
            results.append({
                "plate_index": p_idx,
                "filaments": fils,
                "used_g": round(sum(f["used_g"] for f in fils), 2),
            })
    return results


def check_batch_budget(
    files: list[str],
    primary_slot: str = None,
    safety_margin: float = 1.10,
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """
    Audits total filament required across a multi-plate queue of .gcode.3mf files (including
    all plates inside consolidated multi-plate .gcode.3mf archives) against both the primary
    loaded spool and compatible loaded/staged/unloaded reserve spools.
    """
    ledger = load_ledger(path)
    slots = ledger.get("slots", {})

    # Pre-scan all files & all plates so material-aware auto-slot selection works accurately
    plate_entries = []
    required_by_material: dict[str, float] = {}
    for fpath in files:
        plates = read_3mf_all_plates_used_grams(fpath)
        fname = Path(fpath).name
        multi = len(plates) > 1
        for p in plates:
            label = f"{fname}#plate_{p['plate_index']}" if multi else fname
            for fil in p["filaments"]:
                fam = _material_family(fil.get("type", ""))
                required_by_material[fam] = round(required_by_material.get(fam, 0.0) + fil["used_g"], 2)
            plate_entries.append({
                "label": label,
                "plate_index": p["plate_index"],
                "filaments": p["filaments"],
                "used_g": p["used_g"],
            })

    dominant_mat = (
        max(required_by_material.items(), key=lambda kv: kv[1])[0]
        if required_by_material
        else ""
    )

    prim_key = normalize_slot_key(primary_slot) if primary_slot else None
    if prim_key is None:
        loaded_keys = sorted(
            [k for k, v in slots.items() if v.get("status", "loaded") == "loaded"],
            key=lambda x: (0, int(x)) if x.isdigit() else (1, x),
        )
        if dominant_mat:
            mat_matches = [
                k for k in loaded_keys
                if _material_family(slots[k].get("material", "")) == dominant_mat
            ]
            prim_key = mat_matches[0] if mat_matches else (loaded_keys[0] if loaded_keys else None)
        else:
            prim_key = loaded_keys[0] if loaded_keys else None

    prim_entry = slots.get(prim_key) if prim_key else None
    prim_profile = prim_entry.get("profile") if prim_entry else None
    prim_mat = str(prim_entry.get("material", "")).upper() if prim_entry else ""
    prim_color = str(prim_entry.get("color_hex", "")).upper() if prim_entry else ""

    loaded_compat = []
    reserve_compat = []
    for k, e in sorted(slots.items(), key=lambda kv: (0, int(kv[0])) if kv[0].isdigit() else (1, kv[0])):
        same_prof = bool(prim_profile and e.get("profile") == prim_profile)
        same_mat_col = bool(
            prim_mat
            and str(e.get("material", "")).upper() == prim_mat
            and (not prim_color or str(e.get("color_hex", "")).upper() == prim_color)
        )
        if prim_entry is None or same_prof or same_mat_col:
            st = e.get("status", "loaded")
            rec = {
                "slot": k,
                "name": e.get("name"),
                "brand": e.get("brand"),
                "profile": e.get("profile"),
                "status": st,
                "remaining_g": float(e.get("remaining_g", 0.0)),
            }
            if st == "loaded":
                loaded_compat.append(rec)
            else:
                reserve_compat.append(rec)

    prim_rem = (
        float(prim_entry.get("remaining_g", 0.0))
        if (prim_entry and prim_entry.get("status", "loaded") == "loaded")
        else 0.0
    )
    loaded_total = round(sum(s["remaining_g"] for s in loaded_compat), 1)
    reserve_total = round(sum(s["remaining_g"] for s in reserve_compat), 1)
    combined_total = round(loaded_total + reserve_total, 1)

    per_plate = []
    cum_g = 0.0
    for pe in plate_entries:
        g = pe["used_g"]
        cum_g = round(cum_g + g, 2)
        per_plate.append({
            "file": pe["label"],
            "plate_index": pe["plate_index"],
            "used_g": g,
            "cumulative_g": cum_g,
            "primary_remaining_after_g": round(prim_rem - cum_g, 1),
            "needs_refill_on_this_plate": (prim_rem - cum_g) < 0,
        })

    req_margin = round(cum_g * safety_margin, 1)
    return {
        "primary_slot": prim_key,
        "primary_spool": prim_entry.get("name") if prim_entry else None,
        "primary_remaining_g": round(prim_rem, 1),
        "required_total_g": round(cum_g, 1),
        "required_by_material_g": required_by_material,
        "required_with_margin_g": req_margin,
        "safety_margin_pct": int(round((safety_margin - 1.0) * 100)),
        "fits_primary_spool": prim_rem >= cum_g,
        "fits_primary_with_margin": prim_rem >= req_margin,
        "primary_leftover_g": round(prim_rem - cum_g, 1),
        "loaded_compatible_total_g": loaded_total,
        "reserve_compatible_total_g": reserve_total,
        "combined_compatible_total_g": combined_total,
        "fits_combined_with_margin": combined_total >= req_margin,
        "loaded_spools": loaded_compat,
        "reserve_spools": reserve_compat,
        "per_plate": per_plate,
    }


def sync_to_spoolman(
    spoolman_url: str = None,
    path: Path = DEFAULT_LEDGER_PATH,
    timeout_s: float = 5.0,
) -> dict:
    """
    Optional REST synchronization with a self-hosted Spoolman server (SPOOLMAN_URL in .env).
    Matches existing Spoolman spools by comment tag 'studio_slot:<k>' or reports remote inventory.
    """
    base_url = (spoolman_url or os.getenv("SPOOLMAN_URL", "")).strip().rstrip("/")
    if not base_url:
        return {"synced": False, "configured": False, "error": "SPOOLMAN_URL is not configured in environment/.env."}

    ledger = load_ledger(path)
    try:
        req = urllib.request.Request(f"{base_url}/api/v1/spool", method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            remote_spools = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"synced": False, "configured": True, "url": base_url, "error": f"Spoolman unreachable: {exc}"}

    remote_by_slot: dict[str, dict] = {}
    for sp in remote_spools if isinstance(remote_spools, list) else []:
        comment = str(sp.get("comment") or "")
        for tok in comment.split():
            if tok.startswith("studio_slot:"):
                remote_by_slot[tok.split(":", 1)[1].strip()] = sp

    updated = []
    unmatched = []
    for slot_key, entry in ledger.get("slots", {}).items():
        rem_sp = remote_by_slot.get(slot_key)
        if not rem_sp or "id" not in rem_sp:
            unmatched.append(slot_key)
            continue
        sp_id = rem_sp["id"]
        body = json.dumps({"remaining_weight": float(entry.get("remaining_g", 0.0))}).encode("utf-8")
        patch_req = urllib.request.Request(
            f"{base_url}/api/v1/spool/{sp_id}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="PATCH",
        )
        try:
            with urllib.request.urlopen(patch_req, timeout=timeout_s) as resp:
                if resp.status == 200:
                    updated.append({"slot": slot_key, "spoolman_id": sp_id, "remaining_g": entry.get("remaining_g")})
        except Exception as exc:
            unmatched.append(f"{slot_key} (PATCH failed: {exc})")

    return {
        "synced": True,
        "configured": True,
        "url": base_url,
        "remote_spool_count": len(remote_spools) if isinstance(remote_spools, list) else 0,
        "updated": updated,
        "unmatched_slots": unmatched,
    }


def print_ledger_table(ledger: dict, path: Path = DEFAULT_LEDGER_PATH):
    slots = ledger.get("slots", {})
    print(f"\n=== LOCAL SPOOL LEDGER (profiles/{Path(path).name}) ===")
    if not slots:
        print("  (No spools registered yet. Use 'set --slot 2 --profile deeplee_petg_rapid --weight 1000')")
    else:
        for k in sorted(slots.keys(), key=lambda x: (0, int(x)) if x.isdigit() else (1, x)):
            e = slots[k]
            init_g = float(e.get("initial_weight_g", 1000.0)) or 1000.0
            rem_g = float(e.get("remaining_g", 0.0))
            pct = int(round(100.0 * rem_g / init_g))
            dried = e.get("dried_at") or "not recorded"
            st = str(e.get("status", "loaded")).upper()
            label = f"Slot {k}" if k.isdigit() else ("Bowden" if k == "bowden" else "External")
            print(
                f"  {label:8s} [{st:8s}] | {e.get('name', '?'):28s} | Profile: {e.get('profile', '?'):20s} | "
                f"{rem_g:6.1f} / {init_g:6.1f} g ({pct:3d}%) | Dried: {dried}"
            )
    print("=================================================\n")


def main():
    parser = argparse.ArgumentParser(description="Local Spool Ledger & AMS Slot Mapper (Bambu Lab P1S / X2D)")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer ledger (p1s -> spools.json, x2d -> spools_x2d.json)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    printer_parent = argparse.ArgumentParser(add_help=False)
    printer_parent.add_argument("--printer", choices=["p1s", "x2d"], default=argparse.SUPPRESS, help="Target printer ledger (p1s or x2d)")

    p_list = sub.add_parser("list", parents=[printer_parent], help="Show all registered spools")
    p_list.add_argument("--json", action="store_true")

    p_set = sub.add_parser("set", parents=[printer_parent], help="Register or update a spool in an AMS slot (1..4, external, or bowden)")
    p_set.add_argument("--slot", required=True, help="AMS slot 1..4, 'external', or 'bowden' (X2D rear Bowden nozzle)")
    p_set.add_argument("--profile", required=True, help="Profile name/alias from profiles/*.json")
    p_set.add_argument("--weight", type=float, default=1000.0, help="Initial net spool weight in grams")
    p_set.add_argument("--remaining", type=float, default=None, help="Current remaining grams (defaults to --weight)")
    p_set.add_argument("--name", default=None, help="Friendly spool name")
    p_set.add_argument("--brand", default=None, help="Spool brand")
    p_set.add_argument("--color", default=None, help="Color hex (e.g. #000000)")
    p_set.add_argument("--status", default="loaded", choices=["loaded", "unloaded", "staged", "reserve"], help="Spool load state in AMS")
    p_set.add_argument("--notes", default="", help="Optional notes")
    p_set.add_argument("--allow-custom", action="store_true", help="Allow registering a profile not found in profiles/*.json")

    p_rm = sub.add_parser("remove", parents=[printer_parent], help="Remove a slot from the ledger")
    p_rm.add_argument("--slot", required=True)

    p_ded = sub.add_parser("deduct", parents=[printer_parent], help="Deduct used grams from a tracked slot")
    p_ded.add_argument("--slot", required=True)
    p_ded.add_argument("--grams", type=float, required=True)
    p_ded.add_argument("--job", default="manual")

    p_ded3 = sub.add_parser("deduct-3mf", parents=[printer_parent], help="Deduct filament usage from a sliced .gcode.3mf")
    p_ded3.add_argument("--file", required=True)
    p_ded3.add_argument("--ams-mapping", default="0", help="Comma-separated 0-based AMS slot indices (e.g. 0,1; 253=bowden, 254=external)")
    p_ded3.add_argument("--plate", type=int, default=1)
    p_ded3.add_argument("--scale", type=float, default=1.0, help="Proportional multiplier in [0..1] (e.g. 0.45 for canceled print)")

    p_hist = sub.add_parser("history", parents=[printer_parent], help="Show local print job history journal")
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export-opentag3d", parents=[printer_parent], help="Export a slot as OpenTag3D NFC JSON")
    p_exp.add_argument("--slot", required=True)
    p_exp.add_argument("--out", default=None)

    p_imp = sub.add_parser("import-opentag3d", parents=[printer_parent], help="Import an OpenTag3D NFC JSON file into a slot")
    p_imp.add_argument("--slot", required=True)
    p_imp.add_argument("--file", required=True)
    p_imp.add_argument("--status", default="loaded", choices=["loaded", "unloaded", "staged", "reserve"])

    p_dry = sub.add_parser("mark-dried", parents=[printer_parent], help="Record AMS drying completion timestamp")
    p_dry.add_argument("--slots", nargs="*", default=None, help="Specific slots (defaults to all tracked AMS 1..4)")
    p_dry.add_argument("--temp", type=int, default=65)
    p_dry.add_argument("--hours", type=int, default=6)

    p_res = sub.add_parser("resolve", parents=[printer_parent], help="Resolve profile & remaining weight for a slot")
    p_res.add_argument("--slot", required=True)

    p_bud = sub.add_parser("check-budget", parents=[printer_parent], help="Check multi-plate filament budget against loaded + reserve spools")
    p_bud.add_argument("--files", nargs="+", required=True, help="List of sliced .gcode.3mf files to print")
    p_bud.add_argument("--slot", default=None, help="Primary loaded AMS slot (1..4, external, or bowden)")
    p_bud.add_argument("--margin", type=float, default=1.10, help="Safety margin multiplier (default 1.10 = +10%)")
    p_bud.add_argument("--json", action="store_true")

    p_sm = sub.add_parser("sync-spoolman", parents=[printer_parent], help="Optionally push local remaining weights to Spoolman (SPOOLMAN_URL)")
    p_sm.add_argument("--url", default=None, help="Override SPOOLMAN_URL")

    args = parser.parse_args()
    ledger_path = get_ledger_path(getattr(args, "printer", None))

    if args.cmd == "list":
        ledger = load_ledger(path=ledger_path)
        if args.json:
            print(json.dumps(ledger, indent=2, ensure_ascii=False))
        else:
            print_ledger_table(ledger, path=ledger_path)

    elif args.cmd == "set":
        entry = set_slot(
            slot=args.slot,
            profile=args.profile,
            weight_g=args.weight,
            remaining_g=args.remaining,
            name=args.name,
            brand=args.brand,
            color_hex=args.color,
            status=args.status,
            notes=args.notes,
            allow_custom=args.allow_custom,
            path=ledger_path,
        )
        print(json.dumps(entry, indent=2, ensure_ascii=False))

    elif args.cmd == "remove":
        ok = remove_slot(args.slot, path=ledger_path)
        print(f"[+] Removed slot {args.slot}: {ok}")

    elif args.cmd == "deduct":
        res = deduct_grams(args.slot, args.grams, job_name=args.job, path=ledger_path)
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.cmd == "deduct-3mf":
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()]
        res = deduct_from_3mf(args.file, ams_mapping=mapping, plate_index=args.plate, scale_factor=args.scale, path=ledger_path)
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.cmd == "history":
        hist = load_print_history()
        jobs = hist.get("jobs", [])[-max(1, args.limit):]
        if args.json:
            print(json.dumps({"total": len(hist.get("jobs", [])), "jobs": jobs}, indent=2, ensure_ascii=False))
        else:
            print(f"\n=== LOCAL PRINT HISTORY (last {len(jobs)} of {len(hist.get('jobs', []))}) ===")
            for j in jobs:
                print(
                    f"  {j['ts']} | {j['status']:7s} ({j['progress_pct']:3d}%) | "
                    f"{j['used_g']:6.1f}g | {j['duration_min']:5.1f}m | {j['job']}"
                )
            print("==============================================\n")

    elif args.cmd == "export-opentag3d":
        tag = export_opentag3d(args.slot, path=ledger_path)
        txt = json.dumps(tag, indent=2, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(txt + "\n", encoding="utf-8")
            print(f"[+] Exported OpenTag3D JSON to {args.out}")
        else:
            print(txt)

    elif args.cmd == "import-opentag3d":
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        entry = import_opentag3d(args.slot, payload, status=args.status, path=ledger_path)
        print(json.dumps(entry, indent=2, ensure_ascii=False))

    elif args.cmd == "mark-dried":
        updated = mark_dried(slots=args.slots, temp_c=args.temp, hours=args.hours, path=ledger_path)
        print(json.dumps({"marked_dried_slots": updated, "temp_c": args.temp, "hours": args.hours}, indent=2))

    elif args.cmd == "resolve":
        entry = get_slot(args.slot, path=ledger_path)
        if not entry:
            print(json.dumps({"found": False, "slot": args.slot}, indent=2))
            sys.exit(1)
        print(json.dumps({"found": True, **entry}, indent=2, ensure_ascii=False))

    elif args.cmd == "check-budget":
        rep = check_batch_budget(args.files, primary_slot=args.slot, safety_margin=args.margin, path=ledger_path)
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            print("\n=== MULTI-PLATE FILAMENT BUDGET CHECK ===")
            print(f"  Primary Slot {rep['primary_slot']}: {rep['primary_spool']} ({rep['primary_remaining_g']:.1f} g loaded)")
            print(f"  Queue Total: {rep['required_total_g']:.1f} g (+{rep['safety_margin_pct']}% margin = {rep['required_with_margin_g']:.1f} g)")
            if rep.get("required_by_material_g"):
                print(f"  By Material: {rep['required_by_material_g']}")
            print(f"  Fits Primary Spool Alone: {'YES' if rep['fits_primary_spool'] else 'NO'} (leftover: {rep['primary_leftover_g']:+.1f} g)")
            print(f"  Compatible Reserve/Unloaded: {rep['reserve_compatible_total_g']:.1f} g | Combined Total: {rep['combined_compatible_total_g']:.1f} g")
            for p in rep["per_plate"]:
                flag = " [REFILL NEEDED]" if p["needs_refill_on_this_plate"] else " [OK]"
                print(f"    - {p['file']}: {p['used_g']:.1f} g (cum {p['cumulative_g']:.1f} g, primary left {p['primary_remaining_after_g']:+.1f} g){flag}")
            print("=========================================\n")

    elif args.cmd == "sync-spoolman":
        res = sync_to_spoolman(spoolman_url=args.url, path=ledger_path)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res.get("synced"):
            sys.exit(1)


if __name__ == "__main__":
    main()
