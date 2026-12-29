"""
Deep G-Code & .gcode.3mf Inspector for Bambu Lab P1S
---------------------------------------------------
Stream-parses sliced .gcode or each Metadata/plate_*.gcode independently inside
a .gcode.3mf archive to audit:
1. Pressure Advance M900 K values actually emitted into G-code (supports T<n>).
2. AMS filament toolchanges (M620 S<n>) and accurate M620.11 long-retract cycles.
3. Auxiliary fan PWM (M106 P2) AND chamber exhaust fan PWM (M106 P3) during body.
4. Ultra-short layer durations (< 5.0 s), INCLUDING the final layer, with G2/G3 arc length.
5. Cutter exclusion zone (18x28 mm) checked via exact segment-AABB & G2/G3 arc sampling.
6. Long unsupported single-span bridges (> 25.0 mm) inside '; FEATURE: Bridge'.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import zipfile
from pathlib import Path

M900_RE = re.compile(r"\bM900\s+(?:T\d+\s+)?K([0-9]*\.?[0-9]+)", re.IGNORECASE)
M620_RE = re.compile(r"^M620\s+S(\d+)A?", re.IGNORECASE)
M620_10_FLUSH_RE = re.compile(r"^M620\.10\b.*\bL([^\s;]+)", re.IGNORECASE)
M620_11_RETRACT_RE = re.compile(r"^M620\.11\s+S1\b.*\bE-", re.IGNORECASE)
VG1_E_RE = re.compile(r"^;VG1\b.*\bE([^\s;]+)", re.IGNORECASE)
SYNC_T_RE = re.compile(r"^SYNC\b.*\bT([^\s;]+)", re.IGNORECASE)
TOTAL_FIL_LEN_RE = re.compile(r"^;\s*total filament length \[mm\]\s*:\s*(.+)$", re.IGNORECASE)
TOTAL_FIL_WT_RE = re.compile(r"^;\s*total filament weight \[g\]\s*:\s*(.+)$", re.IGNORECASE)
M400_U1_RE = re.compile(r"^M400\s+U1\b", re.IGNORECASE)
M106_P2_RE = re.compile(r"^M106\s+P2\s+S(\d+)", re.IGNORECASE)
M106_P3_RE = re.compile(r"^M106\s+P3\s+S(\d+)", re.IGNORECASE)
M104_109_RE = re.compile(r"^M10[49]\s+(?:T\d+\s+)?[SR]([0-9]*\.?[0-9]+)", re.IGNORECASE)
M140_190_RE = re.compile(r"^M1[49]0\s+[SR]([0-9]*\.?[0-9]+)", re.IGNORECASE)
M141_191_RE = re.compile(r"^M1[49]1\s+[SR]([0-9]*\.?[0-9]+)", re.IGNORECASE)
G_MOVE_RE = re.compile(r"^G([0123])\s+(.+)$")


def _extract_gcode_plates(path: Path) -> list[tuple[str, list[str]]]:
    if path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            plate_gcodes = sorted(
                n for n in zf.namelist()
                if n.startswith("Metadata/plate_") and n.endswith(".gcode")
            )
            if not plate_gcodes:
                raise FileNotFoundError(f"No Metadata/plate_*.gcode found inside {path}")
            return [
                (pg, zf.read(pg).decode("utf-8", errors="replace").splitlines())
                for pg in plate_gcodes
            ]
    return [(path.name, path.read_text(encoding="utf-8", errors="replace").splitlines())]


def _parse_move_coords(params: str) -> dict[str, float]:
    vals: dict[str, float] = {}
    for tok in params.split():
        if not tok or tok[0] == ";":
            break
        prefix = tok[0].upper()
        try:
            vals[prefix] = float(tok[1:])
        except ValueError:
            continue
    return vals


def _segment_intersects_box(
    x0: float, y0: float, x1: float, y1: float,
    bx0: float = 0.0, by0: float = 0.0, bx1: float = 18.0, by1: float = 28.0,
) -> bool:
    """Exact Liang-Barsky 2D segment vs AABB intersection test."""
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - bx0), (dx, bx1 - x0), (-dy, y0 - by0), (dy, by1 - y0)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            t = q / p
            if p < 0.0:
                if t > t1:
                    return False
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return False
                if t < t1:
                    t1 = t
    return t0 <= t1


def _sample_arc_points(
    x0: float, y0: float, x1: float, y1: float,
    i_off: float, j_off: float, cw: bool,
) -> tuple[float, list[tuple[float, float]]]:
    """Computes exact arc length and sampled points along a planar G2 (CW) / G3 (CCW) arc."""
    cx = x0 + i_off
    cy = y0 + j_off
    r = math.hypot(i_off, j_off)
    if r < 1e-6:
        return math.hypot(x1 - x0, y1 - y0), [(x0, y0), (x1, y1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if cw:
        sweep = a0 - a1
        if sweep <= 1e-9:
            sweep += 2.0 * math.pi
        delta = -sweep
    else:
        sweep = a1 - a0
        if sweep <= 1e-9:
            sweep += 2.0 * math.pi
        delta = sweep
    arc_len = r * sweep
    n_steps = max(2, min(64, int(math.ceil(arc_len / 2.0))))
    pts = [(cx + r * math.cos(a0 + delta * (k / n_steps)), cy + r * math.sin(a0 + delta * (k / n_steps))) for k in range(n_steps + 1)]
    return arc_len, pts


def inspect_gcode(path_str: str, is_petg: bool = False, printer: str = None) -> dict:
    """Audits sliced G-code (.gcode or .gcode.3mf) per-plate for Bambu Lab P1S or X2D calibration & safety."""
    from printer_profiles import get_printer_spec, normalize_printer_key

    path = Path(path_str).resolve()
    if not path.exists():
        raise FileNotFoundError(f"G-code file not found: {path}")

    plates = _extract_gcode_plates(path)
    auto_x2d = any(
        "x2d start gcode" in "\n".join(lines[:200]).lower() or "bambu lab x2d" in "\n".join(lines[:80]).lower()
        for _, lines in plates
    )
    printer_key = normalize_printer_key(printer) if printer else ("x2d" if auto_x2d else "p1s")
    spec = get_printer_spec(printer_key)
    check_cutter_box = spec.get("cutter_exclude_xy") is not None

    m900_values: list[float] = []
    filament_swaps = 0
    aux_fan_max_pwm = 0
    exhaust_fan_max_pwm = 0
    chamber_temps_c: list[int] = []
    layer_count = 0
    short_layers_under_5s = 0
    long_bridges_over_25mm = 0
    pause_z_heights: list[float] = []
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
    nozzle_temps_c: list[int] = []
    bed_temps_c: list[int] = []
    bed_exclusion_violations = 0
    total_lines = 0
    arc_moves_count = 0
    total_extrusion_moves = 0
    plate_results: list[dict] = []
    plate_format_issues: list[str] = []

    for plate_name, lines in plates:
        total_lines += len(lines)
        # Per-plate isolated state (prevents Plate 2 start G-code from bleeding into Plate 1!)
        last_extruder = None
        curr_x = curr_y = curr_z = 0.0
        curr_e = 0.0
        relative_e = True
        curr_feed_mm_min = 3000.0
        in_bridge = False
        plate_layers = 0
        plate_extrusion_moves = 0
        layer_time_s = 0.0
        in_body = False
        in_machine_end = False
        in_custom_gcode = False
        corrupt_value_issues: list[str] = []

        def _check_sane_float(raw_tok: str, lo: float, hi: float, label: str) -> None:
            if len(corrupt_value_issues) >= 5:
                return
            try:
                val = float(raw_tok)
            except ValueError:
                corrupt_value_issues.append(f"{plate_name}: non-numeric {label} ({raw_tok!r})")
                return
            if not math.isfinite(val) or val < lo or val > hi:
                corrupt_value_issues.append(f"{plate_name}: corrupt/out-of-range {label} ({raw_tok!r})")

        for raw in lines:
            line = raw.strip()
            if not line:
                continue

            if line.startswith(";"):
                low = line.lower()
                m_vg1 = VG1_E_RE.match(line)
                if m_vg1:
                    _check_sane_float(m_vg1.group(1), -500.0, 2000.0, ";VG1 flush extrusion E")
                    continue
                m_tlen = TOTAL_FIL_LEN_RE.match(line)
                if m_tlen:
                    for tok in m_tlen.group(1).split(","):
                        if tok.strip():
                            _check_sane_float(tok.strip(), 0.0, 500_000.0, "total filament length [mm]")
                    continue
                m_twt = TOTAL_FIL_WT_RE.match(line)
                if m_twt:
                    for tok in m_twt.group(1).split(","):
                        if tok.strip():
                            _check_sane_float(tok.strip(), 0.0, 50_000.0, "total filament weight [g]")
                    continue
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
                    in_machine_end = True
                elif low.startswith("; machine_end_gcode_start") or low.startswith("; executable_block_end"):
                    if in_body and plate_layers >= 1 and 0.0 < layer_time_s < 5.0:
                        short_layers_under_5s += 1
                    in_body = False
                    in_machine_end = True
                    in_bridge = False
                    layer_time_s = 0.0
                elif low.startswith("; z_height:"):
                    try:
                        curr_z = float(line.split(":", 1)[1].strip())
                    except ValueError:
                        pass
                elif low.startswith("; change_layer") or low.startswith(";layer_change"):
                    if in_body and plate_layers >= 1 and 0.0 < layer_time_s < 5.0:
                        short_layers_under_5s += 1
                    in_body = True
                    in_custom_gcode = False
                    plate_layers += 1
                    layer_count += 1
                    layer_time_s = 0.0
                    in_bridge = False
                elif low.startswith("; feature:"):
                    in_bridge = "bridge" in low
                    if "ironing" in low:
                        ironing_detected = True
                    in_custom_gcode = "custom" in low
                continue

            code = line.split(";", 1)[0].strip()
            if not code:
                continue

            u_code = code.upper()
            if u_code.startswith("M82"):
                relative_e = False
                continue
            if u_code.startswith("M83"):
                relative_e = True
                continue
            if u_code.startswith("G92"):
                toks92 = _parse_move_coords(code[3:])
                if "E" in toks92:
                    curr_e = toks92["E"]
                continue

            m900 = M900_RE.search(code)
            if m900:
                k_val = round(float(m900.group(1)), 4)
                if k_val not in m900_values:
                    m900_values.append(k_val)

            if M620_11_RETRACT_RE.match(code):
                long_retract_m620_11_count += 1

            m_fl = M620_10_FLUSH_RE.match(code)
            if m_fl:
                _check_sane_float(m_fl.group(1), 0.0, 2000.0, "M620.10 flush length L")

            m_sync = SYNC_T_RE.match(code)
            if m_sync:
                _check_sane_float(m_sync.group(1), 0.0, 3600.0, "SYNC wait T")

            if M400_U1_RE.match(code):
                pause_z_heights.append(round(curr_z, 3))

            m620 = M620_RE.match(code)
            if m620:
                slot = int(m620.group(1))
                if slot < 255:
                    if last_extruder is not None and slot != last_extruder:
                        filament_swaps += 1
                    last_extruder = slot

            m106_p2 = M106_P2_RE.match(code)
            if m106_p2 and in_body:
                pwm = int(m106_p2.group(1))
                if pwm > aux_fan_max_pwm:
                    aux_fan_max_pwm = pwm

            m106_p3 = M106_P3_RE.match(code)
            if m106_p3 and not in_machine_end:
                pwm3 = int(m106_p3.group(1))
                if pwm3 > exhaust_fan_max_pwm:
                    exhaust_fan_max_pwm = pwm3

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

            m_ch = M141_191_RE.match(code)
            if m_ch:
                cv = int(round(float(m_ch.group(1))))
                if cv > 0 and cv not in chamber_temps_c:
                    chamber_temps_c.append(cv)

            gm = G_MOVE_RE.match(code)
            if gm:
                g_num = gm.group(1)
                toks = _parse_move_coords(gm.group(2))
                nx = toks.get("X")
                ny = toks.get("Y")
                nz = toks.get("Z")
                ne = toks.get("E")
                nf = toks.get("F")
                if nz is not None:
                    curr_z = nz
                if nf is not None and nf > 0:
                    curr_feed_mm_min = nf

                if ne is not None:
                    delta_e = ne if relative_e else (ne - curr_e)
                    curr_e = (curr_e + ne) if relative_e else ne
                else:
                    delta_e = 0.0
                is_extruding = (g_num in ("1", "2", "3")) and (delta_e > 1e-6)

                px = nx if nx is not None else curr_x
                py = ny if ny is not None else curr_y

                if g_num in ("2", "3"):
                    arc_moves_count += 1
                    i_off = toks.get("I", 0.0)
                    j_off = toks.get("J", 0.0)
                    dist, arc_pts = _sample_arc_points(curr_x, curr_y, px, py, i_off, j_off, cw=(g_num == "2"))
                    if dist > 0.0 and in_body:
                        layer_time_s += dist / max(curr_feed_mm_min / 60.0, 1.0)
                    if is_extruding and dist > 1e-6 and in_body:
                        plate_extrusion_moves += 1
                        total_extrusion_moves += 1
                    if check_cutter_box and is_extruding and in_body and plate_layers >= 1 and not in_custom_gcode:
                        if any(
                            _segment_intersects_box(arc_pts[k][0], arc_pts[k][1], arc_pts[k + 1][0], arc_pts[k + 1][1])
                            for k in range(len(arc_pts) - 1)
                        ):
                            bed_exclusion_violations += 1
                else:
                    dist = math.hypot(px - curr_x, py - curr_y)
                    if dist > 0.0 and in_body:
                        layer_time_s += dist / max(curr_feed_mm_min / 60.0, 1.0)
                    if is_extruding and dist > 1e-6 and in_body:
                        plate_extrusion_moves += 1
                        total_extrusion_moves += 1
                    if check_cutter_box and is_extruding and in_body and plate_layers >= 1 and not in_custom_gcode:
                        if _segment_intersects_box(curr_x, curr_y, px, py):
                            bed_exclusion_violations += 1
                    # Flag single unsupported bridge segments > 25 mm (not summed zig-zag rasters)
                    if in_bridge and is_extruding and dist > 25.0:
                        long_bridges_over_25mm += 1

                curr_x, curr_y = px, py

        # Final layer of plate duration check (previously dropped!)
        if in_body and plate_layers >= 1 and 0.0 < layer_time_s < 5.0:
            short_layers_under_5s += 1

        p_issues = []
        non_empty_lines = sum(1 for ln in lines if ln.strip())
        if non_empty_lines == 0:
            p_issues.append(f"{plate_name}: empty G-code file (0 lines).")
        elif plate_layers == 0:
            p_issues.append(
                f"{plate_name}: zero recognized print layers (missing '; CHANGE_LAYER' / ';LAYER_CHANGE' markers)."
            )
        elif plate_extrusion_moves == 0:
            p_issues.append(f"{plate_name}: zero print extrusion moves detected in recognized layer body.")
        p_issues.extend(corrupt_value_issues)
        plate_format_issues.extend(p_issues)
        plate_results.append({
            "plate": plate_name,
            "lines": len(lines),
            "layers": plate_layers,
            "extrusion_moves": plate_extrusion_moves,
            "issues": p_issues,
        })

    issues: list[str] = list(plate_format_issues)
    warnings: list[str] = []
    if is_petg and aux_fan_max_pwm > 0:
        issues.append(f"PETG Auxiliary fan active in G-code (M106 P2 S{aux_fan_max_pwm}) -- risks warping!")
    if bed_exclusion_violations > 0:
        issues.append(f"Detected {bed_exclusion_violations} extrusion move(s) intersecting 18x28mm filament cutter zone!")
    if is_petg and exhaust_fan_max_pwm > 140:
        warnings.append(f"High chamber exhaust on PETG (M106 P3 S{exhaust_fan_max_pwm}, {round(exhaust_fan_max_pwm / 2.55)}%) -- risks cold draft/warping.")
    if quiet_mode_detected and exhaust_fan_max_pwm > 90:
        warnings.append(f"Quiet mode active but chamber exhaust reached M106 P3 S{exhaust_fan_max_pwm} (>35%).")
    if is_petg and not m900_values and printer_key == "p1s":
        warnings.append("No M900 K<value> pressure advance found in G-code (AMS slot cali_idx=-1 may fall back to k=0.02).")
    if short_layers_under_5s > 0:
        warnings.append(f"Detected {short_layers_under_5s} layer(s) under 5.0s duration -- check cooling/min-layer-time for spires.")
    if long_bridges_over_25mm > 0:
        warnings.append(f"Detected {long_bridges_over_25mm} single bridge span(s) longer than 25.0 mm.")

    return {
        "file": path.name,
        "printer": printer_key,
        "plates_scanned": len(plates),
        "plate_results": plate_results,
        "lines_scanned": total_lines,
        "layer_count": layer_count,
        "extrusion_moves": total_extrusion_moves,
        "arc_moves_count": arc_moves_count,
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
        "chamber_temps_c": chamber_temps_c,
        "bed_exclusion_violations": bed_exclusion_violations,
        "aux_fan_max_pwm": aux_fan_max_pwm,
        "exhaust_fan_max_pwm": exhaust_fan_max_pwm,
        "short_layers_under_5s": short_layers_under_5s,
        "long_bridges_over_25mm": long_bridges_over_25mm,
        "issues": issues,
        "warnings": warnings,
        "passed_gcode_audit": len(issues) == 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Deep G-Code & .gcode.3mf Inspector for Bambu Lab P1S / X2D")
    parser.add_argument("input", help="Path to .gcode or .gcode.3mf file")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer ('p1s' or 'x2d'; auto-detects X2D if omitted)")
    parser.add_argument("--petg", action="store_true", help="Enforce strict PETG checks (Aux fan == 0, M900 PA)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    res = inspect_gcode(args.input, is_petg=args.petg, printer=args.printer)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("\n=== BAMBU P1S G-CODE AUDIT ===")
        print(f"File:               {res['file']} ({res['plates_scanned']} plate(s), {res['lines_scanned']} lines, {res['layer_count']} layers, {res['arc_moves_count']} arcs)")
        print(f"M900 PA Values:     {res['m900_pa_values'] or 'None found'}")
        print(f"AMS Filament Swaps: {res['filament_swaps']} (LongRetract M620.11={res['long_retract_m620_11_count']})")
        print(f"Pauses (M400 U1):   {res['pause_z_heights'] or 'None'}")
        print(
            f"Post-Process:       Ironing={res['ironing_detected']} | BrickLayers={res['brick_layers_detected']} "
            f"| SineInfill={res['sine_infill_detected']} | ZAA={res['zaa_detected']} | NPIron={res['non_planar_ironing_detected']}"
        )
        print(f"Modes (G-code):     FastStart={res['fast_start_detected']} | LowPoopStart={res['low_poop_start_detected']} | Quiet={res['quiet_mode_detected']} | PostVent={res['post_vent_detected']}")
        print(f"Temps (Noz/Bed C):  Nozzle={res['nozzle_temps_c'] or 'N/A'} | Bed={res['bed_temps_c'] or 'N/A'}")
        print(f"Cutter Zone (18x28):{res['bed_exclusion_violations']} violation(s)")
        print(f"Aux / Exhaust PWM:  Aux={res['aux_fan_max_pwm']} / 255 | Exhaust={res['exhaust_fan_max_pwm']} / 255")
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
