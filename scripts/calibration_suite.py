"""
Bambu Lab P1S Rapid Filament Calibration Suite & Profile Generator
-----------------------------------------------------------------
1. Generates a verified, non-colliding ~15-minute P1S calibration card:
   - 20.00 x 20.00 x 8.00 mm XY accuracy reference block
   - 5-step clearance gauge slots (0.10..0.30 mm)
   - Dedicated stepped 45 / 55 / 65 deg overhang test ramp (zero collisions!)
   - Exact 16.0 mm clear-span bridge test window
   - Properly placed M3 brass heat-set insert test boss & pocket
   - 6 x 2 mm magnet press-fit pocket with >= 2.0 mm clearance walls
2. Merges calibrated nozzle presets into profiles/<slug>.json without clobbering other nozzles.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

from build123d import (
    Align,
    Axis,
    Box,
    BuildLine,
    BuildPart,
    BuildSketch,
    Cylinder,
    Locations,
    Mode,
    Plane,
    Polyline,
    Pos,
    chamfer,
    extrude,
    make_face,
)

from cad_core import export_cad_part, make_heat_set_insert_cutter
from printer_profiles import PROFILES_DIR as _CANONICAL_PROFILES_DIR, get_writable_profiles_dir

PROFILES_DIR = get_writable_profiles_dir()


def generate_calibration_coupon(
    output_dir: str,
    name: str = "p1s_calibration_coupon",
    nozzle_mm: float = 0.4,
) -> dict:
    """Generates and nozzle-aware DFM-validates a non-colliding all-in-one P1S calibration card."""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    card_w, card_d, base_h = 84.0, 48.0, 4.0
    clearances = [0.10, 0.15, 0.20, 0.25, 0.30]

    with BuildPart() as card:
        Box(card_w, card_d, base_h, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 1. Exact 20.00 x 20.00 x 8.00 mm XY accuracy reference block (front-left: X=[-38..-18], Y=[-20..0])
        with Locations((-28.0, -10.0, base_h)):
            Box(20.0, 20.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 2. 5-step clearance gauge slots (upper-left row: X=[-34..-2], Y=[+12])
        for idx, clr in enumerate(clearances):
            sx = -34.0 + idx * 8.0
            with Locations((sx, 12.0, -0.2)):
                Box(4.0 + clr, 8.0 + clr, base_h + 0.6, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)

        # 3. Dedicated stepped 45 / 55 / 65 deg overhang ramp (front-right: X=[+14..+38], Y=[-21..-11], zero collisions!)
        # Plane.XZ normal points -Y -> offset(+11.0) starts at Y=-11.0 and extrudes along -Y to Y=-21.0
        h_step = 4.0
        dx45 = h_step * math.tan(math.radians(45.0))
        dx55 = h_step * math.tan(math.radians(55.0))
        dx65 = h_step * math.tan(math.radians(65.0))
        x_base_l = 12.0
        x_base_r = 22.0
        with BuildSketch(Plane.XZ.offset(11.0)):
            with BuildLine():
                Polyline(
                    [
                        (x_base_l, base_h),
                        (x_base_r, base_h),
                        (x_base_r + dx45, base_h + h_step),
                        (x_base_r + dx45 + dx55, base_h + 2.0 * h_step),
                        (x_base_r + dx45 + dx55 + dx65, base_h + 3.0 * h_step),
                        (x_base_l, base_h + 3.0 * h_step),
                    ],
                    close=True,
                )
            make_face()
        extrude(amount=10.0)

        # 4. Exact 16.0 mm clear-span bridge test window (center-front: pillars X=[-12..-8] and X=[+8..+12], span=16.0 mm)
        with Locations((-10.0, -12.0, base_h)):
            Box(4.0, 12.0, 6.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((+10.0, -12.0, base_h)):
            Box(4.0, 12.0, 6.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0.0, -12.0, base_h + 4.4)):
            Box(24.0, 12.0, 1.6, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 5. M3 brass heat-set insert test boss (upper-right: X=+32, Y=+12) + 6x2 mm magnet pocket (X=+16, Y=+12)
        with Locations((32.0, 12.0, base_h)):
            Box(10.0, 10.0, 5.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

        with Locations((16.0, 12.0, base_h - 2.24)):
            Cylinder(radius=3.09, height=2.44, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)

        bot_edges = card.part.faces().sort_by(Axis.Z)[0].edges()
        if bot_edges:
            chamfer(bot_edges, length=0.6)

    # Explicitly place & subtract M3 heat-set cutter from top of the M3 boss (Z = base_h + 5.0 = 9.0 downward)
    m3_cut = Pos(32.0, 12.0, base_h + 5.0 + 0.05) * make_heat_set_insert_cutter("M3").mirror(Plane.XY)
    final_card = card.part - m3_cut

    res = export_cad_part(final_card, name, target_dir=str(out_dir), nozzle_mm=nozzle_mm)
    res["nozzle_mm"] = nozzle_mm
    res["tests_included"] = [
        "20x20x8 mm XY accuracy block",
        "0.10/0.15/0.20/0.25/0.30 mm clearance slots",
        "Stepped 45 / 55 / 65 deg overhang ramp",
        "16.0 mm clear-span bridge window",
        "M3 brass heat-set insert pocket (boss Z=9.0 mm)",
        "6x2 mm magnet press-fit hole (6.18 x 2.24 mm)",
    ]
    return res


def save_calibrated_profile(
    profile_name: str,
    material_type: str = "PETG-HF",
    nozzle_mm: float = 0.4,
    nozzle_temp: int = 240,
    bed_temp: int = 75,
    flow_ratio: float = 0.96,
    pa_k: float = 0.035,
    mvs: float = 21.0,
    color_hex: str = "#1A1A1A",
    notes: str = "",
    printer: str = None,
) -> Path:
    """Writes or merges a nozzle entry into a schema-compatible filament preset JSON in profiles/."""
    import math
    import os
    from printer_profiles import get_printer_spec

    spec = get_printer_spec(printer)
    max_bed_c = float(spec.get("max_bed_temp_c", 100))
    max_noz_c = float(spec.get("max_nozzle_temp_c", 300))
    max_flow_s = float(spec.get("max_flow_mm3_s", 22.0))

    for lbl, val, lo, hi in (
        ("nozzle_mm", nozzle_mm, 0.15, 1.2),
        ("nozzle_temp", nozzle_temp, 150.0, max_noz_c),
        ("bed_temp", bed_temp, 0.0, max_bed_c),
        ("flow_ratio", flow_ratio, 0.5, 1.5),
        ("pa_k", pa_k, 0.0, 0.5),
        ("mvs", mvs, 0.5, max_flow_s),
    ):
        fv = float(val)
        if not math.isfinite(fv) or fv < lo or fv > hi:
            raise ValueError(
                f"Invalid calibration parameter '{lbl}'={val!r}: must be finite and in [{lo}, {hi}] "
                f"for {spec['display_name']}."
            )

    slug = re.sub(r"[^a-z0-9_]+", "_", profile_name.lower().strip()).strip("_")
    if not slug:
        raise ValueError(f"Invalid profile_name {profile_name!r}")
    is_petg = "petg" in material_type.lower()
    nz_key = f"{float(nozzle_mm):.1f}"

    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PROFILES_DIR / f"{slug}.json"
    existing = {}
    if out_path.exists():
        # Preserve malformed/unreadable existing preset files rather than silently wiping them (L02)!
        try:
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(
                f"Existing preset '{out_path}' is unreadable or malformed JSON ({exc}); "
                "refusing to overwrite."
            ) from exc
        if not isinstance(loaded, dict):
            raise RuntimeError(f"Existing preset '{out_path}' must contain a JSON object; refusing to overwrite.")
        existing = loaded
    elif PROFILES_DIR == get_writable_profiles_dir() and _CANONICAL_PROFILES_DIR != PROFILES_DIR:
        # When creating a user override for a bundled preset inside an installed wheel, seed
        # non-calibrated metadata/aliases/other nozzles from the bundled read-only preset (R4).
        bundled_path = _CANONICAL_PROFILES_DIR / f"{slug}.json"
        if bundled_path.is_file():
            try:
                loaded = json.loads(bundled_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except Exception:
                pass

    nozzles = dict(existing.get("nozzles") or {})
    nozzles[nz_key] = {
        "nozzle_mm": float(nozzle_mm),
        "nozzle_first_layer": int(nozzle_temp),
        "nozzle_other_layers": int(nozzle_temp),
        "bed_temp": int(bed_temp),
        "flow_ratio": round(float(flow_ratio), 3),
        "pressure_advance_k": round(float(pa_k), 4),
        "max_volumetric_speed_mm3_s": round(float(mvs), 1),
        "auxiliary_fan_speed": 0 if is_petg else 60,
        "overhang_fan_threshold": "10%" if is_petg else "50%",
    }

    data = {
        **existing,
        "name": profile_name,
        "preset_id": slug,
        "aliases": sorted(set(existing.get("aliases") or []) | {slug}),
        "material": material_type,
        "color_hex": color_hex,
        "density_g_cm3": 1.27 if is_petg else 1.24,
        "drying_recommended": existing.get("drying_recommended") or (
            {"temp_c": 65, "hours": 6, "cooling_temp_c": 45} if is_petg else {"temp_c": 50, "hours": 4, "cooling_temp_c": 40}
        ),
        "notes": notes or existing.get("notes") or f"Calibrated on Bambu Lab P1S ({nz_key}mm nozzle).",
        "temperatures": {
            "nozzle_first_layer": int(nozzle_temp),
            "nozzle_other_layers": int(nozzle_temp),
            "nozzle_range": [min(230, int(nozzle_temp) - 10), max(260 if is_petg else 235, int(nozzle_temp) + 10)],
            "bed_textured_pei": int(bed_temp),
        },
        "extrusion": {
            **(existing.get("extrusion") or {}),
            "flow_ratio": round(float(flow_ratio), 3),
            f"pressure_advance_k_{nz_key.replace('.', '')}mm": round(float(pa_k), 4),
            "retraction_length_mm": 0.8 if is_petg else 0.6,
            "retraction_speed_mm_s": 35,
            "z_hop_mm": 0.4,
            "z_hop_type": "Spiral Lift",
            "inject_m900_start_gcode": True,
            "reduce_infill_retraction": 0 if is_petg else 1,
        },
        "volumetric_limits": {
            "max_volumetric_speed_standard_mm3_s": round(float(mvs), 1),
        },
        "cooling": {
            "part_fan_min": 25 if is_petg else 100,
            "part_fan_max": 50 if is_petg else 100,
            "fan_off_first_layers": 3 if is_petg else 1,
            "auxiliary_fan_speed": 0 if is_petg else 60,
            "exhaust_fan_speed": 40 if is_petg else 70,
            "overhang_fan_speed": 100,
            "overhang_fan_threshold": "10%" if is_petg else "50%",
            "cooling_slowdown_logic": "consistent_surface",
        },
        "nozzles": nozzles,
    }

    tmp_path = out_path.with_name(f"{out_path.stem}.{os.getpid()}.tmp.json")
    try:
        tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Bambu Lab P1S Calibration Suite")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate all-in-one P1S calibration card")
    p_gen.add_argument("--out-dir", required=True, help="Target output directory")
    p_gen.add_argument("--name", default="p1s_calibration_coupon")
    p_gen.add_argument("--nozzle", type=float, choices=[0.2, 0.4, 0.6, 0.8], default=0.4)

    p_save = sub.add_parser("save-profile", help="Save or merge calibrated spool profile into profiles/")
    p_save.add_argument("--name", required=True)
    p_save.add_argument("--material", default="PETG-HF")
    p_save.add_argument("--nozzle", type=float, choices=[0.2, 0.4, 0.6, 0.8], default=0.4)
    p_save.add_argument("--nozzle-temp", type=int, default=240)
    p_save.add_argument("--bed-temp", type=int, default=75)
    p_save.add_argument("--flow", type=float, default=0.96)
    p_save.add_argument("--pa", type=float, default=0.035)
    p_save.add_argument("--mvs", type=float, default=21.0)
    p_save.add_argument("--color", default="#1A1A1A")
    p_save.add_argument("--notes", default="")
    p_save.add_argument("--printer", choices=["p1s", "x2d"], default=None)

    args = parser.parse_args()
    if args.cmd == "generate":
        res = generate_calibration_coupon(args.out_dir, name=args.name, nozzle_mm=args.nozzle)
        print(json.dumps({"step": res["step"], "stl": res["stl"], "3mf": res["3mf"], "passed": res["report"]["passed"]}, indent=2))
        sys.exit(0 if res["report"]["passed"] else 2)
    elif args.cmd == "save-profile":
        path = save_calibrated_profile(
            args.name, args.material, args.nozzle, args.nozzle_temp, args.bed_temp,
            args.flow, args.pa, args.mvs, args.color, args.notes, printer=args.printer,
        )
        print(json.dumps({"saved_profile": str(path)}, indent=2))


if __name__ == "__main__":
    main()
