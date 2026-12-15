"""
Local Spool Ledger & AMS Slot Mapper for Bambu Lab P1S
------------------------------------------------------
Tracks non-RFID spools (DeepLee, custom calibrated filaments) alongside RFID spools,
maps AMS slots (1..4, external) to calibrated profiles/*.json presets, deducts filament
consumption directly from sliced .gcode.3mf files, and logs AMS 2 Pro drying timestamps.
"""

import argparse
import datetime
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "profiles"
DEFAULT_LEDGER_PATH = PROFILES_DIR / "spools.json"
DEFAULT_HISTORY_PATH = PROFILES_DIR / "print_history.json"


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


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


def load_ledger(path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Loads profiles/spools.json or returns an initialized empty ledger structure."""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("slots"), dict):
                return data
        except Exception:
            pass
    return {
        "schema_version": 1,
        "updated_at": _now_iso(),
        "slots": {},
        "history": [],
    }


def save_ledger(data: dict, path: Path = DEFAULT_LEDGER_PATH) -> Path:
    """Persists the spool ledger atomically to JSON."""
    data["updated_at"] = _now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def normalize_slot_key(slot) -> str:
    s = str(slot).strip().lower()
    if s in ("ext", "external", "rear", "254"):
        return "external"
    if s.isdigit() and 1 <= int(s) <= 4:
        return str(int(s))
    raise ValueError(f"Invalid slot '{slot}'. Expected 1..4 or 'external'.")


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
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """Assigns or updates a filament spool in the given AMS slot (1..4 or external), supporting loaded vs unloaded/staged."""
    slot_key = normalize_slot_key(slot)
    avail = discover_available_profiles()
    prof_query = profile.strip().lower().replace("-", "_").replace("+", "_plus").replace(" ", "_")
    prof_path = avail.get(prof_query)
    prof_data = {}
    resolved_stem = prof_query
    if prof_path and prof_path.exists():
        resolved_stem = prof_path.stem
        try:
            prof_data = json.loads(prof_path.read_text(encoding="utf-8"))
        except Exception:
            prof_data = {}

    status_norm = str(status or "loaded").strip().lower()
    if status_norm not in ("loaded", "unloaded", "staged", "reserve"):
        raise ValueError(f"Invalid status '{status}'. Expected 'loaded', 'unloaded', 'staged', or 'reserve'.")

    rem = float(weight_g if remaining_g is None else remaining_g)
    entry = {
        "slot": slot_key,
        "status": status_norm,
        "profile": resolved_stem,
        "name": name or prof_data.get("name", resolved_stem),
        "brand": brand or prof_data.get("vendor", "Unknown"),
        "material": prof_data.get("material", "Unknown"),
        "color_hex": color_hex or prof_data.get("color_hex", "#000000"),
        "initial_weight_g": round(float(weight_g), 1),
        "remaining_g": round(max(0.0, rem), 1),
        "dried_at": None,
        "notes": notes,
        "updated_at": _now_iso(),
    }

    ledger = load_ledger(path)
    prev = ledger["slots"].get(slot_key)
    if prev and prev.get("dried_at") and not notes:
        entry["dried_at"] = prev.get("dried_at")
    ledger["slots"][slot_key] = entry
    save_ledger(ledger, path)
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
    slot_key = normalize_slot_key(slot)
    ledger = load_ledger(path)
    if slot_key in ledger.get("slots", {}):
        del ledger["slots"][slot_key]
        save_ledger(ledger, path)
        return True
    return False


def deduct_grams(
    slot,
    grams: float,
    job_name: str = "manual",
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """Deducts consumed filament grams from a tracked slot and appends to print history."""
    slot_key = normalize_slot_key(slot)
    grams_f = max(0.0, float(grams))
    ledger = load_ledger(path)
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
    # Keep history bounded
    if len(ledger["history"]) > 200:
        ledger["history"] = ledger["history"][-200:]
    save_ledger(ledger, path)
    return {"slot": slot_key, "before_g": before, "used_g": round(grams_f, 2), "remaining_g": after}


def mark_dried(
    slots: list = None,
    temp_c: int = 65,
    hours: int = 6,
    path: Path = DEFAULT_LEDGER_PATH,
) -> list[str]:
    """Stamps dried_at timestamp onto specified AMS slots (or all tracked AMS 1..4 slots)."""
    ledger = load_ledger(path)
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
        save_ledger(ledger, path)
    return updated


def deduct_from_3mf(
    path_to_3mf: str,
    ams_mapping: list[int] = None,
    plate_index: int = 1,
    scale_factor: float = 1.0,
    path: Path = DEFAULT_LEDGER_PATH,
) -> list[dict]:
    """Reads filament used_g per extruder from a sliced .gcode.3mf and deducts mapped ledger slots (supports partial scale_factor in [0, 1])."""
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF not found: {src}")
    scale = max(0.0, min(1.0, float(scale_factor)))

    filaments = []
    with zipfile.ZipFile(src, "r") as zf:
        if "Metadata/slice_info.config" not in zf.namelist():
            raise ValueError(f"{src.name} does not contain Metadata/slice_info.config (not sliced).")
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        plates = root.findall("plate")
        target = None
        for pl in plates:
            for md in pl.findall("metadata"):
                if md.attrib.get("key") == "index" and md.attrib.get("value") == str(plate_index):
                    target = pl
                    break
            if target is not None:
                break
        if target is None and plates:
            target = plates[0]
        if target is not None:
            for fil in target.findall("filament"):
                try:
                    used_g = float(fil.attrib.get("used_g", 0.0))
                except ValueError:
                    used_g = 0.0
                if used_g > 0:
                    filaments.append({
                        "type": fil.attrib.get("type", "Unknown"),
                        "used_g": used_g,
                    })

    mapping = list(ams_mapping) if ams_mapping is not None else list(range(max(1, len(filaments))))
    results = []
    ledger = load_ledger(path)
    for idx, fil in enumerate(filaments):
        slot_0 = mapping[idx] if idx < len(mapping) else 0
        slot_key = "external" if slot_0 == 254 else str(slot_0 + 1)
        eff_g = round(fil["used_g"] * scale, 2)
        if slot_key in ledger.get("slots", {}):
            job_label = src.name if scale >= 0.999 else f"{src.name} ({int(round(scale * 100))}%)"
            res = deduct_grams(slot_key, eff_g, job_name=job_label, path=path)
            results.append(res)
        else:
            results.append({"slot": slot_key, "skipped": True, "reason": "Slot not tracked in ledger", "used_g": eff_g})
    return results


def load_print_history(path: Path = DEFAULT_HISTORY_PATH) -> dict:
    """Loads local print journal (profiles/print_history.json)."""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("jobs"), list):
                return data
        except Exception:
            pass
    return {"schema_version": 1, "updated_at": _now_iso(), "jobs": []}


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
    hist = load_print_history(path)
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
    hist["jobs"].append(rec)
    if len(hist["jobs"]) > 500:
        hist["jobs"] = hist["jobs"][-500:]
    hist["updated_at"] = _now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(hist, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return rec


def export_opentag3d(slot, path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Exports a tracked spool slot in OpenTag3D-compatible JSON schema for third-party NFC tags."""
    entry = get_slot(slot, path=path)
    if not entry:
        raise KeyError(f"Slot {slot} is not registered in {path.name}.")
    avail = discover_available_profiles()
    prof_path = avail.get(str(entry.get("profile", "")).lower())
    prof = json.loads(prof_path.read_text(encoding="utf-8")) if (prof_path and prof_path.exists()) else {}
    temps = prof.get("temperatures", {})
    dry = prof.get("drying_recommended", {})
    color_hex = str(entry.get("color_hex", "#000000")).lstrip("#").upper()
    return {
        "schema": "opentag3d-v1",
        "material_name": entry.get("name", entry.get("profile")),
        "base_material": entry.get("material", "PETG"),
        "manufacturer": entry.get("brand", "Unknown"),
        "color_hex": f"#{color_hex}",
        "diameter_mm": 1.75,
        "density_g_cm3": float(prof.get("density_g_cm3", 1.27)),
        "net_weight_g": float(entry.get("initial_weight_g", 1000.0)),
        "remaining_weight_g": float(entry.get("remaining_g", 0.0)),
        "print_temp_c": int(temps.get("nozzle_other_layers", 240)),
        "bed_temp_c": int(temps.get("bed_textured_pei", 75)),
        "dry_temp_c": int(dry.get("temp_c", 65)),
        "dry_time_h": int(dry.get("hours", 6)),
        "studio_profile": entry.get("profile"),
    }


def import_opentag3d(slot, payload: dict, status: str = "loaded", path: Path = DEFAULT_LEDGER_PATH) -> dict:
    """Registers or updates a spool slot from an OpenTag3D JSON payload."""
    profile_hint = payload.get("studio_profile") or payload.get("base_material") or "deeplee_petg_rapid"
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
        path=path,
    )


def read_3mf_used_grams(path_to_3mf: str, plate_index: int = 1) -> list[dict]:
    """Extracts per-filament used_g from a sliced .gcode.3mf archive."""
    src = Path(path_to_3mf).resolve()
    if not src.exists():
        raise FileNotFoundError(f"3MF not found: {src}")
    filaments = []
    with zipfile.ZipFile(src, "r") as zf:
        if "Metadata/slice_info.config" not in zf.namelist():
            raise ValueError(f"{src.name} does not contain Metadata/slice_info.config (not sliced).")
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        plates = root.findall("plate")
        target = None
        for pl in plates:
            for md in pl.findall("metadata"):
                if md.attrib.get("key") == "index" and md.attrib.get("value") == str(plate_index):
                    target = pl
                    break
            if target is not None:
                break
        if target is None and plates:
            target = plates[0]
        if target is not None:
            for fil in target.findall("filament"):
                try:
                    used_g = float(fil.attrib.get("used_g", 0.0))
                except ValueError:
                    used_g = 0.0
                if used_g > 0:
                    filaments.append({
                        "type": fil.attrib.get("type", "Unknown"),
                        "used_g": round(used_g, 2),
                    })
    return filaments


def check_batch_budget(
    files: list[str],
    primary_slot: str = None,
    safety_margin: float = 1.10,
    path: Path = DEFAULT_LEDGER_PATH,
) -> dict:
    """
    Audits total filament required across a multi-plate queue of .gcode.3mf files against
    both the primary loaded spool and any compatible loaded/staged/unloaded reserve spools.
    """
    ledger = load_ledger(path)
    slots = ledger.get("slots", {})

    prim_key = normalize_slot_key(primary_slot) if primary_slot else None
    if prim_key is None:
        loaded_keys = [k for k, v in slots.items() if v.get("status", "loaded") == "loaded"]
        prim_key = sorted(loaded_keys)[0] if loaded_keys else None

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

    prim_rem = float(prim_entry.get("remaining_g", 0.0)) if (prim_entry and prim_entry.get("status", "loaded") == "loaded") else 0.0
    loaded_total = round(sum(s["remaining_g"] for s in loaded_compat), 1)
    reserve_total = round(sum(s["remaining_g"] for s in reserve_compat), 1)
    combined_total = round(loaded_total + reserve_total, 1)

    per_plate = []
    cum_g = 0.0
    for fpath in files:
        fils = read_3mf_used_grams(fpath)
        g = round(sum(x["used_g"] for x in fils), 2)
        cum_g = round(cum_g + g, 2)
        per_plate.append({
            "file": Path(fpath).name,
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


def print_ledger_table(ledger: dict):
    slots = ledger.get("slots", {})
    print("\n=== LOCAL SPOOL LEDGER (profiles/spools.json) ===")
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
            label = f"Slot {k}" if k.isdigit() else "External"
            print(
                f"  {label:8s} [{st:8s}] | {e.get('name', '?'):28s} | Profile: {e.get('profile', '?'):20s} | "
                f"{rem_g:6.1f} / {init_g:6.1f} g ({pct:3d}%) | Dried: {dried}"
            )
    print("=================================================\n")


def main():
    parser = argparse.ArgumentParser(description="Local Spool Ledger & AMS Slot Mapper for Bambu Lab P1S")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="Show all registered spools")
    p_list.add_argument("--json", action="store_true")

    p_set = sub.add_parser("set", help="Register or update a spool in an AMS slot (1..4 or external)")
    p_set.add_argument("--slot", required=True, help="AMS slot 1..4 or 'external'")
    p_set.add_argument("--profile", required=True, help="Profile name/alias from profiles/*.json")
    p_set.add_argument("--weight", type=float, default=1000.0, help="Initial net spool weight in grams")
    p_set.add_argument("--remaining", type=float, default=None, help="Current remaining grams (defaults to --weight)")
    p_set.add_argument("--name", default=None, help="Friendly spool name")
    p_set.add_argument("--brand", default=None, help="Spool brand")
    p_set.add_argument("--color", default=None, help="Color hex (e.g. #000000)")
    p_set.add_argument("--status", default="loaded", choices=["loaded", "unloaded", "staged", "reserve"], help="Spool load state in AMS")
    p_set.add_argument("--notes", default="", help="Optional notes")

    p_rm = sub.add_parser("remove", help="Remove a slot from the ledger")
    p_rm.add_argument("--slot", required=True)

    p_ded = sub.add_parser("deduct", help="Deduct used grams from a tracked slot")
    p_ded.add_argument("--slot", required=True)
    p_ded.add_argument("--grams", type=float, required=True)
    p_ded.add_argument("--job", default="manual")

    p_ded3 = sub.add_parser("deduct-3mf", help="Deduct filament usage from a sliced .gcode.3mf")
    p_ded3.add_argument("--file", required=True)
    p_ded3.add_argument("--ams-mapping", default="0", help="Comma-separated 0-based AMS slot indices (e.g. 0,1)")
    p_ded3.add_argument("--plate", type=int, default=1)
    p_ded3.add_argument("--scale", type=float, default=1.0, help="Proportional multiplier in [0..1] (e.g. 0.45 for canceled print)")

    p_hist = sub.add_parser("history", help="Show local print job history journal")
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export-opentag3d", help="Export a slot as OpenTag3D NFC JSON")
    p_exp.add_argument("--slot", required=True)
    p_exp.add_argument("--out", default=None)

    p_imp = sub.add_parser("import-opentag3d", help="Import an OpenTag3D NFC JSON file into a slot")
    p_imp.add_argument("--slot", required=True)
    p_imp.add_argument("--file", required=True)
    p_imp.add_argument("--status", default="loaded", choices=["loaded", "unloaded", "staged", "reserve"])

    p_dry = sub.add_parser("mark-dried", help="Record AMS drying completion timestamp")
    p_dry.add_argument("--slots", nargs="*", default=None, help="Specific slots (defaults to all tracked AMS 1..4)")
    p_dry.add_argument("--temp", type=int, default=65)
    p_dry.add_argument("--hours", type=int, default=6)

    p_res = sub.add_parser("resolve", help="Resolve profile & remaining weight for a slot")
    p_res.add_argument("--slot", required=True)

    p_bud = sub.add_parser("check-budget", help="Check multi-plate filament budget against loaded + reserve spools")
    p_bud.add_argument("--files", nargs="+", required=True, help="List of sliced .gcode.3mf files to print")
    p_bud.add_argument("--slot", default=None, help="Primary loaded AMS slot (1..4 or external)")
    p_bud.add_argument("--margin", type=float, default=1.10, help="Safety margin multiplier (default 1.10 = +10%)")
    p_bud.add_argument("--json", action="store_true")

    args = parser.parse_args()

    if args.cmd == "list":
        ledger = load_ledger()
        if args.json:
            print(json.dumps(ledger, indent=2, ensure_ascii=False))
        else:
            print_ledger_table(ledger)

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
        )
        print(json.dumps(entry, indent=2, ensure_ascii=False))

    elif args.cmd == "remove":
        ok = remove_slot(args.slot)
        print(f"[+] Removed slot {args.slot}: {ok}")

    elif args.cmd == "deduct":
        res = deduct_grams(args.slot, args.grams, job_name=args.job)
        print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.cmd == "deduct-3mf":
        mapping = [int(x.strip()) for x in args.ams_mapping.split(",") if x.strip()]
        res = deduct_from_3mf(args.file, ams_mapping=mapping, plate_index=args.plate, scale_factor=args.scale)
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
        tag = export_opentag3d(args.slot)
        txt = json.dumps(tag, indent=2, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(txt + "\n", encoding="utf-8")
            print(f"[+] Exported OpenTag3D JSON to {args.out}")
        else:
            print(txt)

    elif args.cmd == "import-opentag3d":
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        entry = import_opentag3d(args.slot, payload, status=args.status)
        print(json.dumps(entry, indent=2, ensure_ascii=False))

    elif args.cmd == "mark-dried":
        updated = mark_dried(slots=args.slots, temp_c=args.temp, hours=args.hours)
        print(json.dumps({"marked_dried_slots": updated, "temp_c": args.temp, "hours": args.hours}, indent=2))

    elif args.cmd == "resolve":
        entry = get_slot(args.slot)
        if not entry:
            print(json.dumps({"found": False, "slot": args.slot}, indent=2))
            sys.exit(1)
        print(json.dumps({"found": True, **entry}, indent=2, ensure_ascii=False))

    elif args.cmd == "check-budget":
        rep = check_batch_budget(args.files, primary_slot=args.slot, safety_margin=args.margin)
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            print("\n=== MULTI-PLATE FILAMENT BUDGET CHECK ===")
            print(f"  Primary Slot {rep['primary_slot']}: {rep['primary_spool']} ({rep['primary_remaining_g']:.1f} g loaded)")
            print(f"  Queue Total: {rep['required_total_g']:.1f} g (+{rep['safety_margin_pct']}% margin = {rep['required_with_margin_g']:.1f} g)")
            print(f"  Fits Primary Spool Alone: {'YES' if rep['fits_primary_spool'] else 'NO'} (leftover: {rep['primary_leftover_g']:+.1f} g)")
            print(f"  Compatible Reserve/Unloaded: {rep['reserve_compatible_total_g']:.1f} g | Combined Total: {rep['combined_compatible_total_g']:.1f} g")
            for p in rep["per_plate"]:
                flag = " [REFILL NEEDED]" if p["needs_refill_on_this_plate"] else " [OK]"
                print(f"    - {p['file']}: {p['used_g']:.1f} g (cum {p['cumulative_g']:.1f} g, primary left {p['primary_remaining_after_g']:+.1f} g){flag}")
            print("=========================================\n")


if __name__ == "__main__":
    main()
