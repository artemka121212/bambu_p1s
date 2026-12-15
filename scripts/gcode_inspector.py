"""
Deep G-Code & .gcode.3mf Inspector for Bambu Lab P1S
---------------------------------------------------
Stream-parses sliced .gcode or Metadata/plate_*.gcode inside a .gcode.3mf archive to audit:
1. Pressure Advance M900 K values actually emitted into G-code.
2. AMS filament toolchanges (M620 S<n>) and estimated purge swap count.
3. Auxiliary fan PWM (M106 P2 S<n>) — flags critical error if >0 PWM on PETG.
4. Ultra-short layer durations (< 5.0 s) that risk heat-soak / curling on spires.
5. Long unsupported bridge spans (> 25.0 mm) detected inside '; FEATURE: Bridge' blocks.
"""

import argparse
import json
import math
import re
import sys
import zipfile
from pathlib import Path

M900_RE = re.compile(r"M900\s+K([0-9]*\.?[0-9]+)", re.IGNORECASE)
M620_RE = re.compile(r"^M620\s+S(\d+)A?", re.IGNORECASE)
M620_11_RE = re.compile(r"^M620\.11\s+S1\b", re.IGNORECASE)
M400_U1_RE = re.compile(r"^M400\s+U1\b", re.IGNORECASE)
M106_P2_RE = re.compile(r"^M106\s+P2\s+S(\d+)", re.IGNORECASE)
M104_109_RE = re.compile(r"^M10[49]\s+S([0-9]*\.?[0-9]+)", re.IGNORECASE)
M140_190_RE = re.compile(r"^M1[49]0\s+S([0-9]*\.?[0-9]+)", re.IGNORECASE)
G_MOVE_RE = re.compile(r"^G[01]\s+(.+)$")


def _extract_gcode_lines(path: Path) -> list[str]:
    if path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            plate_gcodes = sorted(
                n for n in zf.namelist()
                if n.startswith("Metadata/plate_") and n.endswith(".gcode")
            )
            if not plate_gcodes:
                raise FileNotFoundError(f"No Metadata/plate_*.gcode found inside {path}")
            lines = []
            for pg in plate_gcodes:
                lines.extend(zf.read(pg).decode("utf-8", errors="replace").splitlines())
            return lines
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _parse_move_coords(params: str):
    x = y = z = e = f = None
    for tok in params.split():
        if not tok or tok[0] == ";":
            break
        prefix = tok[0].upper()
        try:
            val = float(tok[1:])
        except ValueError:
            continue
        if prefix == "X":
            x = val
        elif prefix == "Y":
            y = val
        elif prefix == "Z":
            z = val
        elif prefix == "E":
            e = val
        elif prefix == "F":
            f = val
    return x, y, z, e, f


def inspect_gcode(path_str: str, is_petg: bool = False) -> dict:
    """Audits sliced G-code (.gcode or .gcode.3mf) for P1S printability & calibration signals."""
    path = Path(path_str).resolve()
    if not path.exists():
        raise FileNotFoundError(f"G-code file not found: {path}")

    lines = _extract_gcode_lines(path)

    m900_values = []
    filament_swaps = 0
    last_extruder = None
    aux_fan_max_pwm = 0

    curr_x = curr_y = curr_z = 0.0
    curr_feed_mm_min = 3000.0
    in_bridge = False
    bridge_span_mm = 0.0
    long_bridges_over_25mm = 0

    layer_count = 0
    layer_time_s = 0.0
    in_body = False
    short_layers_under_5s = 0
    layer_times = []
    pause_z_heights = []
    long_retract_m620_11_count = 0
    ironing_detected = False
    brick_layers_detected = False
    sine_infill_detected = False
    zaa_detected = False
    non_planar_ironing_detected = False
    fast_start_detected = False
    low_poop_start_detected = False
    quiet_mode_detected = False
    post_vent_detected = False
    nozzle_temps_c = []
    bed_temps_c = []
    bed_exclusion_violations = 0
    in_custom_gcode = False

    for raw in lines:
        line = raw.strip()
        if not line:
            continue

        if line.startswith(";"):
            low = line.lower()
            if low.startswith("; bricklayers_applied"):
                brick_layers_detected = True
            elif low.startswith("; sine_infill_applied"):
                sine_infill_detected = True
            elif low.startswith("; zaa_applied"):
                zaa_detected = True
            elif low.startswith("; non_planar_ironing_applied"):
                non_planar_ironing_detected = True
            elif low.startswith("; fast_start_applied"):
                fast_start_detected = True
            elif low.startswith("; low_poop_start_applied"):
                low_poop_start_detected = True
            elif low.startswith("; quiet_mode_applied"):
                quiet_mode_detected = True
            elif low.startswith("; post_print_vent_applied"):
                post_vent_detected = True
            elif low.startswith("; z_height:"):
                try:
                    curr_z = float(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
            elif low.startswith("; change_layer"):
                if in_body and layer_count >= 1:
                    layer_times.append(layer_time_s)
                    if 0.0 < layer_time_s < 5.0:
                        short_layers_under_5s += 1
                in_body = True
                in_custom_gcode = False
                layer_count += 1
                layer_time_s = 0.0
                if in_bridge and bridge_span_mm > 25.0:
                    long_bridges_over_25mm += 1
                in_bridge = False
                bridge_span_mm = 0.0
            elif low.startswith("; feature:"):
                was_bridge = in_bridge
                in_bridge = "bridge" in low
                if "ironing" in low:
                    ironing_detected = True
                in_custom_gcode = "custom" in low
                if was_bridge and not in_bridge and bridge_span_mm > 25.0:
                    long_bridges_over_25mm += 1
                if not in_bridge:
                    bridge_span_mm = 0.0
            continue

        code = line.split(";", 1)[0].strip()
        if not code:
            continue

        m900 = M900_RE.search(code)
        if m900:
            k_val = round(float(m900.group(1)), 4)
            if k_val not in m900_values:
                m900_values.append(k_val)

        if M620_11_RE.match(code):
            long_retract_m620_11_count += 1

        if M400_U1_RE.match(code):
            pause_z_heights.append(round(curr_z, 3))

        m620 = M620_RE.match(code)
        if m620:
            slot = int(m620.group(1))
            if slot < 255:
                if last_extruder is not None and slot != last_extruder:
                    filament_swaps += 1
                last_extruder = slot

        m106 = M106_P2_RE.match(code)
        if m106 and in_body:
            pwm = int(m106.group(1))
            if pwm > aux_fan_max_pwm:
                aux_fan_max_pwm = pwm

        m_noz = M104_109_RE.match(code)
        if m_noz:
            tv = int(round(float(m_noz.group(1))))
            if (in_body and tv > 0) or (not in_body and tv >= 170):
                if tv not in nozzle_temps_c:
                    nozzle_temps_c.append(tv)

        m_bed = M140_190_RE.match(code)
        if m_bed:
            bv = int(round(float(m_bed.group(1))))
            if bv > 0 and bv not in bed_temps_c:
                bed_temps_c.append(bv)

        gm = G_MOVE_RE.match(code)
        if gm:
            nx, ny, nz, ne, nf = _parse_move_coords(gm.group(1))
            if nz is not None:
                curr_z = nz
            if nf is not None and nf > 0:
                curr_feed_mm_min = nf
            dx = (nx - curr_x) if nx is not None else 0.0
            dy = (ny - curr_y) if ny is not None else 0.0
            dist = math.hypot(dx, dy)
            if dist > 0.0:
                if in_body:
                    layer_time_s += dist / max(curr_feed_mm_min / 60.0, 1.0)
                if in_body and layer_count >= 1 and not in_custom_gcode and ne is not None and ne > 0:
                    px = nx if nx is not None else curr_x
                    py = ny if ny is not None else curr_y
                    if (0.0 <= px <= 18.0 and 0.0 <= py <= 28.0) or (0.0 <= curr_x <= 18.0 and 0.0 <= curr_y <= 28.0):
                        bed_exclusion_violations += 1
                if in_bridge and ne is not None and ne > 0:
                    bridge_span_mm += dist
                elif in_bridge and (ne is None or ne <= 0):
                    if bridge_span_mm > 25.0:
                        long_bridges_over_25mm += 1
                    bridge_span_mm = 0.0
            if nx is not None:
                curr_x = nx
            if ny is not None:
                curr_y = ny

    if in_bridge and bridge_span_mm > 25.0:
        long_bridges_over_25mm += 1

    issues = []
    warnings = []
    if is_petg and aux_fan_max_pwm > 0:
        issues.append(f"PETG Auxiliary fan active in G-code (M106 P2 S{aux_fan_max_pwm}) — risks warping!")
    if bed_exclusion_violations > 0:
        issues.append(f"Detected {bed_exclusion_violations} extrusion move(s) inside 18x28mm filament cutter exclusion zone!")
    if is_petg and not m900_values:
        warnings.append("No M900 K<value> pressure advance found in G-code (AMS slot cali_idx=-1 may fall back to k=0.02).")
    if short_layers_under_5s > 0:
        warnings.append(f"Detected {short_layers_under_5s} layer(s) under 5.0s duration — check cooling/min-layer-time for spires.")
    if long_bridges_over_25mm > 0:
        warnings.append(f"Detected {long_bridges_over_25mm} bridge extrusion(s) longer than 25.0 mm.")

    return {
        "file": path.name,
        "lines_scanned": len(lines),
        "layer_count": layer_count,
        "m900_pa_values": m900_values,
        "filament_swaps": filament_swaps,
        "long_retract_m620_11_count": long_retract_m620_11_count,
        "pause_z_heights": pause_z_heights,
        "ironing_detected": ironing_detected,
        "brick_layers_detected": brick_layers_detected,
        "sine_infill_detected": sine_infill_detected,
        "zaa_detected": zaa_detected,
        "non_planar_ironing_detected": non_planar_ironing_detected,
        "fast_start_detected": fast_start_detected,
        "low_poop_start_detected": low_poop_start_detected,
        "quiet_mode_detected": quiet_mode_detected,
        "post_vent_detected": post_vent_detected,
        "nozzle_temps_c": nozzle_temps_c,
        "bed_temps_c": bed_temps_c,
        "bed_exclusion_violations": bed_exclusion_violations,
        "aux_fan_max_pwm": aux_fan_max_pwm,
        "short_layers_under_5s": short_layers_under_5s,
        "long_bridges_over_25mm": long_bridges_over_25mm,
        "issues": issues,
        "warnings": warnings,
        "passed_gcode_audit": len(issues) == 0,
    }


def main():
    parser = argparse.ArgumentParser(description="Deep G-Code & .gcode.3mf Inspector for Bambu Lab P1S")
    parser.add_argument("input", help="Path to .gcode or .gcode.3mf file")
    parser.add_argument("--petg", action="store_true", help="Enforce strict PETG checks (Aux fan == 0, M900 PA)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    res = inspect_gcode(args.input, is_petg=args.petg)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("\n=== BAMBU P1S G-CODE AUDIT ===")
        print(f"File:               {res['file']} ({res['lines_scanned']} lines, {res['layer_count']} layers)")
        print(f"M900 PA Values:     {res['m900_pa_values'] or 'None found'}")
        print(f"AMS Filament Swaps: {res['filament_swaps']} (LongRetract M620.11={res['long_retract_m620_11_count']})")
        print(f"Pauses (M400 U1):   {res['pause_z_heights'] or 'None'}")
        print(
            f"Post-Process:       Ironing={res['ironing_detected']} | BrickLayers={res['brick_layers_detected']} "
            f"| SineInfill={res['sine_infill_detected']} | ZAA={res['zaa_detected']} | NPIron={res['non_planar_ironing_detected']}"
        )
        print(f"Modes (G-code):     FastStart={res['fast_start_detected']} | LowPoopStart={res['low_poop_start_detected']} | Quiet={res['quiet_mode_detected']} | PostVent={res['post_vent_detected']}")
        print(f"Temps (Noz/Bed °C): Nozzle={res['nozzle_temps_c'] or 'N/A'} | Bed={res['bed_temps_c'] or 'N/A'}")
        print(f"Cutter Zone (18x28):{res['bed_exclusion_violations']} violation(s)")
        print(f"Aux Fan Max PWM:    {res['aux_fan_max_pwm']} / 255")
        print(f"Short Layers <5s:   {res['short_layers_under_5s']}")
        print(f"Long Bridges >25mm: {res['long_bridges_over_25mm']}")
        for err in res["issues"]:
            print(f"  [X] {err}")
        for w in res["warnings"]:
            print(f"  [!] {w}")
        print(f"VERDICT:            {'PASSED' if res['passed_gcode_audit'] else 'FAILED'}")
        print("==============================\n")
    sys.exit(0 if res["passed_gcode_audit"] else 2)


if __name__ == "__main__":
    main()
