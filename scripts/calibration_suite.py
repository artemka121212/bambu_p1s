"""
Bambu Lab P1S Rapid Filament Calibration Suite & Profile Generator
-----------------------------------------------------------------
1. Generates an all-in-one ~15-minute P1S calibration card (20x20x8 mm XY accuracy block,
   0.10..0.30 mm clearance test slots, 45/55/65 deg overhang ramp, 10/20 mm bridge window,
   M3 brass heat-set pocket, and 6x2 mm magnet press-fit hole).
2. Saves calibrated spool presets directly into profiles/<slug>.json matching
   bambu_project_builder.py schema (0.4/0.6 mm PA, 0% Aux fan for PETG, explicit M900).
"""

import argparse
import json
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
    chamfer,
    extrude,
    make_face,
)

from cad_core import export_cad_part, make_heat_set_insert_cutter

PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"


def generate_calibration_coupon(
    output_dir: str,
    name: str = "p1s_calibration_coupon",
    nozzle_mm: float = 0.4,
) -> dict:
    """Generates and DFM-validates a compact all-in-one P1S calibration card."""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    card_w, card_d, base_h = 68.0, 38.0, 4.0
    clearances = [0.10, 0.15, 0.20, 0.25, 0.30]

    with BuildPart() as card:
        Box(card_w, card_d, base_h, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 1. Exact 20.00 x 20.00 x 8.00 mm XY accuracy reference block (left side)
        with Locations((-22.0, -7.0, base_h)):
            Box(20.0, 20.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 2. 5-step clearance gauge slots (upper row)
        for idx, clr in enumerate(clearances):
            sx = -20.0 + idx * 8.0
            with Locations((sx, 11.0, 0.0)):
                Box(4.0 + clr, 8.0 + clr, base_h + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)

        # 3. 45 / 55 / 65 deg overhang test ramp (right-front)
        with BuildSketch(Plane.XZ.offset(-10.0)):
            with BuildLine():
                Polyline(
                    [(8.0, base_h), (28.0, base_h), (32.0, base_h + 7.5), (18.0, base_h + 7.5)],
                    close=True,
                )
            make_face()
        extrude(amount=8.0)

        # 4. 16 mm bridge span window (center-right)
        with Locations((0.0, -7.0, base_h)):
            Box(4.0, 14.0, 6.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((16.0, -7.0, base_h)):
            Box(4.0, 14.0, 6.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((8.0, -7.0, base_h + 4.4)):
            Box(20.0, 14.0, 1.6, align=(Align.CENTER, Align.CENTER, Align.MIN))

        # 5. M3 brass heat-set insert test pocket + 6x2mm magnet press-fit hole
        with Locations((27.0, 11.0, base_h)):
            Box(9.0, 9.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        m3_cut = make_heat_set_insert_cutter("M3")
        with Locations((27.0, 11.0, base_h + 4.0)):
            add_cut = m3_cut.mirror(Plane.XY)
            card.part = card.part - add_cut

        with Locations((18.0, 11.0, base_h - 2.2)):
            Cylinder(radius=3.10, height=2.5, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)

        bot_edges = card.part.faces().sort_by(Axis.Z)[0].edges()
        if bot_edges:
            chamfer(bot_edges, length=0.6)

    res = export_cad_part(card.part, name, target_dir=str(out_dir))
    res["nozzle_mm"] = nozzle_mm
    res["tests_included"] = [
        "20x20x8mm XY accuracy block",
        "0.10/0.15/0.20/0.25/0.30 mm clearance slots",
        "Overhang ramp",
        "16 mm bridge window",
        "M3 brass heat-set insert pocket",
        "6x2 mm magnet press-fit hole",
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
) -> Path:
    """Writes a schema-compatible filament preset JSON into d:\\AI\\3d\\profiles\\."""
    slug = re.sub(r"[^a-z0-9_]+", "_", profile_name.lower().strip()).strip("_")
    is_petg = "petg" in material_type.lower()
    nz_key = f"{float(nozzle_mm):.1f}"

    data = {
        "name": profile_name,
        "material": material_type,
        "color_hex": color_hex,
        "density_g_cm3": 1.28 if is_petg else 1.24,
        "notes": notes or f"Calibrated on Bambu Lab P1S ({nz_key}mm nozzle).",
        "temperatures": {
            "nozzle_first_layer": int(nozzle_temp),
            "nozzle_other_layers": int(nozzle_temp),
            "bed_textured_pei": int(bed_temp),
        },
        "extrusion": {
            "flow_ratio": round(float(flow_ratio), 3),
            "pressure_advance_k_04mm": round(float(pa_k), 4) if abs(nozzle_mm - 0.4) < 0.05 else (0.035 if is_petg else 0.020),
            "pressure_advance_k_06mm": round(float(pa_k), 4) if abs(nozzle_mm - 0.6) < 0.05 else (0.024 if is_petg else 0.016),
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
            "part_fan_max": 45 if is_petg else 100,
            "fan_off_first_layers": 3 if is_petg else 1,
            "auxiliary_fan_speed": 0 if is_petg else 60,
            "exhaust_fan_speed": 40 if is_petg else 70,
            "overhang_fan_speed": 100,
            "overhang_fan_threshold": "50%",
        },
        "nozzles": {
            nz_key: {
                "nozzle_first_layer": int(nozzle_temp),
                "nozzle_other_layers": int(nozzle_temp),
                "bed_temp": int(bed_temp),
                "flow_ratio": round(float(flow_ratio), 3),
                "pressure_advance_k": round(float(pa_k), 4),
                "max_volumetric_speed_mm3_s": round(float(mvs), 1),
                "auxiliary_fan_speed": 0 if is_petg else 60,
            }
        },
    }

    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PROFILES_DIR / f"{slug}.json"
    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Bambu Lab P1S Calibration Suite")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate all-in-one P1S calibration card")
    p_gen.add_argument("--out-dir", required=True, help="Target output directory")
    p_gen.add_argument("--name", default="p1s_calibration_coupon")
    p_gen.add_argument("--nozzle", type=float, choices=[0.4, 0.6], default=0.4)

    p_save = sub.add_parser("save-profile", help="Save calibrated spool profile into profiles/")
    p_save.add_argument("--name", required=True)
    p_save.add_argument("--material", default="PETG-HF")
    p_save.add_argument("--nozzle", type=float, choices=[0.4, 0.6], default=0.4)
    p_save.add_argument("--nozzle-temp", type=int, default=240)
    p_save.add_argument("--bed-temp", type=int, default=75)
    p_save.add_argument("--flow", type=float, default=0.96)
    p_save.add_argument("--pa", type=float, default=0.035)
    p_save.add_argument("--mvs", type=float, default=21.0)
    p_save.add_argument("--color", default="#1A1A1A")
    p_save.add_argument("--notes", default="")

    args = parser.parse_args()
    if args.cmd == "generate":
        res = generate_calibration_coupon(args.out_dir, name=args.name, nozzle_mm=args.nozzle)
        print(json.dumps({"step": res["step"], "stl": res["stl"], "3mf": res["3mf"], "passed": res["report"]["passed"]}, indent=2))
        sys.exit(0 if res["report"]["passed"] else 2)
    elif args.cmd == "save-profile":
        path = save_calibrated_profile(
            args.name, args.material, args.nozzle, args.nozzle_temp, args.bed_temp,
            args.flow, args.pa, args.mvs, args.color, args.notes,
        )
        print(json.dumps({"saved_profile": str(path)}, indent=2))


if __name__ == "__main__":
    main()
