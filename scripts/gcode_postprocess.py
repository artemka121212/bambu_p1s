"""
G-Code & .gcode.3mf Post-Processing Powerhouse (Bambu Lab P1S)
---------------------------------------------------------------
Provides 4 precision G-code transformations supporting both raw .gcode and Bambu .gcode.3mf
(automatically updating Metadata/plate_*.gcode.md5 checksums inside .3mf archives):
1. apply_brick_layers  — Interlocking half-layer shifted inner perimeters (+Z tensile strength).
2. create_layer_rescue — Safe XY-only-homing print recovery from a measured failure Z height.
3. inject_pause_gcode  — Exact Z-height M400 U1 pause insertion for magnets/nuts.
4. apply_fuzzy_band    — Z-bounded outer-wall micro-texture (grip zones without ruining threads).
"""

import argparse
import hashlib
import json
import math
import re
import sys
import zipfile
from pathlib import Path

E_TOKEN_RE = re.compile(r"\bE(-?[0-9]*\.?[0-9]+)")
G_XY_RE = re.compile(r"^G([01])\s+(.+)$")


def _load_gcode_source(input_path: Path) -> tuple[bool, list[tuple[str, list[str]]]]:
    """
    Loads G-code lines from .gcode or .gcode.3mf.
    Returns (is_3mf, [(archive_member_or_name, lines), ...]).
    """
    if input_path.suffix.lower() == ".3mf":
        plates = []
        with zipfile.ZipFile(input_path, "r") as zf:
            plate_names = sorted(
                n for n in zf.namelist()
                if n.startswith("Metadata/plate_") and n.endswith(".gcode")
            )
            if not plate_names:
                raise FileNotFoundError(f"No Metadata/plate_*.gcode found inside {input_path}")
            for pn in plate_names:
                text = zf.read(pn).decode("utf-8", errors="replace")
                plates.append((pn, text.splitlines()))
        return True, plates

    text = input_path.read_text(encoding="utf-8", errors="replace")
    return False, [(input_path.name, text.splitlines())]


def _write_gcode_output(
    input_path: Path,
    output_path: Path,
    is_3mf: bool,
    processed_plates: list[tuple[str, list[str]]],
):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not is_3mf:
        _, lines = processed_plates[0]
        output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return

    plate_bytes = {}
    plate_md5 = {}
    for member, lines in processed_plates:
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        plate_bytes[member] = payload
        plate_md5[f"{member}.md5"] = hashlib.md5(payload).hexdigest().encode("ascii")

    tmp_zip = output_path.with_suffix(".post.tmp.zip")
    with zipfile.ZipFile(input_path, "r") as zin, zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        written_md5 = set()
        for item in zin.infolist():
            if item.filename in plate_bytes:
                zout.writestr(item.filename, plate_bytes[item.filename])
            elif item.filename in plate_md5:
                zout.writestr(item.filename, plate_md5[item.filename])
                written_md5.add(item.filename)
            else:
                zout.writestr(item.filename, zin.read(item.filename))
        for md5_name, md5_data in plate_md5.items():
            if md5_name not in written_md5:
                zout.writestr(md5_name, md5_data)
    if output_path.exists():
        output_path.unlink()
    tmp_zip.rename(output_path)


def _parse_g_tokens(params: str) -> dict:
    vals = {}
    for tok in params.split():
        if not tok or tok[0] == ";":
            break
        k = tok[0].upper()
        try:
            vals[k] = float(tok[1:])
        except ValueError:
            continue
    return vals


def _scale_e_in_line(line: str, mult: float) -> str:
    if abs(mult - 1.0) < 1e-6:
        return line

    def _repl(m):
        val = float(m.group(1))
        if val <= 0.0:
            return m.group(0)
        return f"E{val * mult:.5f}"

    code_part, sep, comment_part = line.partition(";")
    new_code = E_TOKEN_RE.sub(_repl, code_part)
    return f"{new_code}{sep}{comment_part}" if sep else new_code


def _split_lines_by_layer(lines: list[str]) -> tuple[list[str], list[dict]]:
    """Splits Bambu G-code into preamble lines and per-layer dictionaries."""
    preamble = []
    layers = []
    curr = None
    for ln in lines:
        low = ln.strip().lower()
        if low.startswith("; change_layer"):
            if curr is not None:
                layers.append(curr)
            curr = {"lines": [ln], "z": None, "lh": None}
        elif curr is None:
            preamble.append(ln)
        else:
            curr["lines"].append(ln)
            if low.startswith("; z_height:"):
                try:
                    curr["z"] = float(ln.split(":", 1)[1].strip())
                except ValueError:
                    pass
            elif low.startswith("; layer_height:"):
                try:
                    curr["lh"] = float(ln.split(":", 1)[1].strip())
                except ValueError:
                    pass
    if curr is not None:
        layers.append(curr)
    return preamble, layers


def _brick_process_plate(
    lines: list[str],
    default_lh: float,
    z_shift_ratio: float,
    extrusion_mult: float,
    start_layer: int,
) -> tuple[list[str], dict]:
    preamble, layers = _split_lines_by_layer(lines)
    if not layers:
        return lines, {"layers_modified": 0, "loops_shifted": 0}

    total_layers = len(layers)
    layers_modified = 0
    loops_shifted = 0

    out_lines = [f"; BRICKLAYERS_APPLIED z_shift_ratio={z_shift_ratio} mult={extrusion_mult}"] + preamble

    for idx, lyr in enumerate(layers):
        l_lines = lyr["lines"]
        l_z = lyr["z"]
        l_lh = lyr["lh"] or default_lh
        has_shell_surface = any(
            ln.strip().lower().startswith(("; feature: top surface", "; feature: bottom surface"))
            for ln in l_lines
        )
        eligible = (
            idx >= max(1, start_layer - 1)
            and idx < total_layers - 2
            and not has_shell_surface
            and l_z is not None
        )
        if not eligible:
            out_lines.extend(l_lines)
            continue

        z_shift = round(l_lh * z_shift_ratio, 3)
        shifted_z = round(l_z + z_shift, 3)

        # Extract inner-wall spans & segment loops
        new_layer_lines = []
        in_inner = False
        inner_buf = []

        def _flush_inner(buf: list[str]) -> tuple[list[str], int]:
            # Segment into loops: a loop starts at an extruding G1 after travel/retract
            segments = []
            curr_seg = []
            curr_extruding = False
            for bl in buf:
                st = bl.strip()
                code = st.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                is_extrude = False
                if gm and gm.group(1) == "1":
                    toks = _parse_g_tokens(gm.group(2))
                    if toks.get("E", 0.0) > 0.0 and ("X" in toks or "Y" in toks):
                        is_extrude = True
                if is_extrude and not curr_extruding:
                    if curr_seg:
                        segments.append(("travel", curr_seg))
                    curr_seg = [bl]
                    curr_extruding = True
                elif not is_extrude and curr_extruding and code:
                    segments.append(("loop", curr_seg))
                    curr_seg = [bl]
                    curr_extruding = False
                else:
                    curr_seg.append(bl)
            if curr_seg:
                segments.append(("loop" if curr_extruding else "travel", curr_seg))

            loop_count = sum(1 for kind, _ in segments if kind == "loop")
            if loop_count < 2:
                return buf, 0

            res_buf = []
            loop_idx = 0
            shifted_here = 0
            z_is_raised = False
            for kind, seg in segments:
                if kind == "loop":
                    if loop_idx % 2 == 1:
                        if not z_is_raised:
                            res_buf.append(f"G1 Z{shifted_z:.3f} F3000 ; BrickLayers shift +{z_shift:.3f}")
                            z_is_raised = True
                        for sl in seg:
                            res_buf.append(_scale_e_in_line(sl, extrusion_mult))
                        shifted_here += 1
                    else:
                        if z_is_raised:
                            res_buf.append(f"G1 Z{l_z:.3f} F3000 ; BrickLayers restore Z")
                            z_is_raised = False
                        res_buf.extend(seg)
                    loop_idx += 1
                else:
                    if z_is_raised:
                        res_buf.append(f"G1 Z{l_z:.3f} F3000 ; BrickLayers restore Z")
                        z_is_raised = False
                    res_buf.extend(seg)
            if z_is_raised:
                res_buf.append(f"G1 Z{l_z:.3f} F3000 ; BrickLayers restore Z")
            return res_buf, shifted_here

        layer_shifts = 0
        for ln in l_lines:
            low = ln.strip().lower()
            if low.startswith("; feature:"):
                if in_inner:
                    flushed, sc = _flush_inner(inner_buf)
                    new_layer_lines.extend(flushed)
                    layer_shifts += sc
                    inner_buf = []
                in_inner = "inner wall" in low
                new_layer_lines.append(ln)
            elif in_inner:
                inner_buf.append(ln)
            else:
                new_layer_lines.append(ln)

        if in_inner and inner_buf:
            flushed, sc = _flush_inner(inner_buf)
            new_layer_lines.extend(flushed)
            layer_shifts += sc

        if layer_shifts > 0:
            layers_modified += 1
            loops_shifted += layer_shifts
        out_lines.extend(new_layer_lines)

    return out_lines, {"layers_modified": layers_modified, "loops_shifted": loops_shifted}


def apply_brick_layers(
    input_path: str,
    output_path: str = None,
    layer_height: float = 0.20,
    z_shift_ratio: float = 0.5,
    extrusion_mult: float = 1.04,
    start_layer: int = 2,
) -> dict:
    """Applies interlocking half-layer Z-offset to alternating inner perimeters for +15-25% Z strength."""
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_brick{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    processed = []
    tot_layers = 0
    tot_loops = 0
    for member, lines in plates:
        new_lines, st = _brick_process_plate(lines, layer_height, z_shift_ratio, extrusion_mult, start_layer)
        processed.append((member, new_lines))
        tot_layers += st["layers_modified"]
        tot_loops += st["loops_shifted"]

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "brick-layers",
        "input": str(src),
        "output": str(dst),
        "layers_modified": tot_layers,
        "loops_shifted": tot_loops,
        "z_shift_ratio": z_shift_ratio,
        "extrusion_mult": extrusion_mult,
    }


def create_layer_rescue(
    input_path: str,
    output_path: str = None,
    resume_z_mm: float = 5.0,
    safe_z_lift_mm: float = 5.0,
) -> dict:
    """
    Creates a print-recovery G-code / .gcode.3mf starting from resume_z_mm.
    Strictly homes ONLY X and Y (G28 X Y) — NEVER homes Z (no G28/G29) so the bed never crashes into the part!
    """
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_rescue_z{resume_z_mm:.2f}{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    member, lines = plates[0]
    preamble, layers = _split_lines_by_layer(lines)
    if not layers:
        raise ValueError("No '; CHANGE_LAYER' markers found in G-code.")

    target_idx = None
    for idx, lyr in enumerate(layers):
        if lyr["z"] is not None and lyr["z"] >= resume_z_mm - 0.02:
            target_idx = idx
            break
    if target_idx is None:
        raise ValueError(f"No layer found with Z >= {resume_z_mm:.2f} mm.")

    actual_z = layers[target_idx]["z"]
    nozzle_temp = 240
    bed_temp = 75
    m900_line = None
    part_fan = "M106 P1 S80"
    exhaust_fan = "M106 P3 S102"
    active_m620 = None

    scan_lines = preamble + [ln for lyr in layers[:target_idx] for ln in lyr["lines"]]
    for ln in scan_lines:
        code = ln.split(";", 1)[0].strip()
        if not code:
            continue
        m = re.match(r"^M10[49]\s+S(\d+)", code)
        if m and int(m.group(1)) > 150:
            nozzle_temp = int(m.group(1))
        mb = re.match(r"^M1[49]0\s+S(\d+)", code)
        if mb and int(mb.group(1)) > 25:
            bed_temp = int(mb.group(1))
        if re.match(r"^M900\s+K", code):
            m900_line = code
        if re.match(r"^M106\s+P1\s+S\d+", code):
            part_fan = code
        if re.match(r"^M106\s+P3\s+S\d+", code):
            exhaust_fan = code
        ms = re.match(r"^M620\s+S(\d+)", code)
        if ms and int(ms.group(1)) < 255:
            active_m620 = f"M620 S{ms.group(1)}A"

    park_z = round(actual_z + safe_z_lift_mm, 3)
    rescue_header = [
        "; ================================================================",
        f"; BAMBU P1S LAYER RESCUE — Resume from Z={actual_z:.3f} mm (Layer {target_idx + 1})",
        "; OPERATOR PRE-CHECK: Part MUST remain firmly attached to PEI bed.",
        f"; Position nozzle safely >= {park_z:.2f} mm above bed before starting!",
        "; Safety: Uses XY-only homing (G28 X Y). Z-homing & bed-leveling skipped.",
        "; ================================================================",
        "G90 ; absolute positioning",
        "M83 ; relative extrusion",
        f"M140 S{bed_temp} ; start heating bed",
        f"M104 S{nozzle_temp} ; start heating nozzle",
        f"M190 S{bed_temp} ; wait for bed",
        f"M109 S{nozzle_temp} ; wait for nozzle",
        "G28 X Y ; home XY ONLY — NEVER home Z into printed part!",
        f"G92 Z{park_z:.3f} ; assume nozzle parked at safe height {park_z:.3f} mm",
        "G1 X10 Y10 F6000 ; move clear for prime",
        "G1 E2.0 F300 ; small prime",
        "G92 E0",
        part_fan,
        exhaust_fan,
    ]
    if active_m620:
        rescue_header.append(active_m620)
    if m900_line:
        rescue_header.append(m900_line)
    rescue_header.append(f"G1 Z{actual_z:.3f} F1200 ; descend to resume layer Z")

    rescued_lines = rescue_header
    for lyr in layers[target_idx:]:
        rescued_lines.extend(lyr["lines"])

    _write_gcode_output(src, dst, is_3mf, [(member, rescued_lines)])
    return {
        "operation": "layer-rescue",
        "input": str(src),
        "output": str(dst),
        "requested_z_mm": resume_z_mm,
        "actual_resume_z_mm": actual_z,
        "resume_layer": target_idx + 1,
        "skipped_layers": target_idx,
        "kept_layers": len(layers) - target_idx,
    }


def inject_pause_gcode(
    input_path: str,
    output_path: str = None,
    pause_z_mm: float = 4.0,
    comment: str = "Pause for embedded hardware",
) -> dict:
    """Inserts M400 U1 at the first layer with Z >= pause_z_mm."""
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_pause{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    member, lines = plates[0]
    preamble, layers = _split_lines_by_layer(lines)
    injected_z = None
    out_lines = list(preamble)
    for lyr in layers:
        l_lines = list(lyr["lines"])
        if injected_z is None and lyr["z"] is not None and lyr["z"] >= pause_z_mm - 0.02:
            insert_at = 1
            for j, ln in enumerate(l_lines[:6]):
                if ln.strip().lower().startswith("; z_height:"):
                    insert_at = j + 1
                    break
            l_lines.insert(insert_at, f"M400 U1 ; {comment} (Z={lyr['z']:.3f}mm)")
            injected_z = lyr["z"]
        out_lines.extend(l_lines)

    if injected_z is None:
        raise ValueError(f"No layer found with Z >= {pause_z_mm:.2f} mm for pause injection.")

    _write_gcode_output(src, dst, is_3mf, [(member, out_lines)])
    return {
        "operation": "inject-pause",
        "input": str(src),
        "output": str(dst),
        "requested_z_mm": pause_z_mm,
        "injected_z_mm": injected_z,
    }


def apply_fuzzy_band(
    input_path: str,
    output_path: str = None,
    z_min: float = 5.0,
    z_max: float = 25.0,
    amplitude_mm: float = 0.25,
    point_dist_mm: float = 0.8,
) -> dict:
    """Applies deterministic perpendicular micro-texture to '; FEATURE: Outer wall' only inside [z_min .. z_max]."""
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_fuzzy{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    member, lines = plates[0]

    curr_x = curr_y = curr_z = 0.0
    in_outer_wall = False
    moves_fuzzified = 0
    step_idx = 0
    out_lines = []

    for ln in lines:
        st = ln.strip()
        if st.startswith(";"):
            low = st.lower()
            if low.startswith("; z_height:"):
                try:
                    curr_z = float(st.split(":", 1)[1].strip())
                except ValueError:
                    pass
            elif low.startswith("; feature:"):
                in_outer_wall = "outer wall" in low
            out_lines.append(ln)
            continue

        code = st.split(";", 1)[0].strip()
        gm = G_XY_RE.match(code)
        if not gm:
            out_lines.append(ln)
            continue

        toks = _parse_g_tokens(gm.group(2))
        if "Z" in toks:
            curr_z = toks["Z"]
        nx = toks.get("X", curr_x)
        ny = toks.get("Y", curr_y)
        ne = toks.get("E", 0.0)
        nf = toks.get("F")

        if (
            in_outer_wall
            and gm.group(1) == "1"
            and z_min <= curr_z <= z_max
            and ne > 0.0
            and ("X" in toks or "Y" in toks)
        ):
            dx = nx - curr_x
            dy = ny - curr_y
            dist = math.hypot(dx, dy)
            if dist > 0.15:
                n_seg = max(1, int(math.ceil(dist / max(point_dist_mm, 0.25))))
                perp_x = -dy / dist
                perp_y = dx / dist
                f_str = f" F{int(round(nf))}" if nf is not None else ""
                for si in range(1, n_seg + 1):
                    t = si / n_seg
                    bx = curr_x + dx * t
                    by = curr_y + dy * t
                    if si < n_seg:
                        step_idx += 1
                        wave = math.sin(step_idx * 2.39996) * amplitude_mm
                        px = bx + perp_x * wave
                        py = by + perp_y * wave
                    else:
                        px, py = nx, ny
                    out_lines.append(f"G1 X{px:.3f} Y{py:.3f} E{ne / n_seg:.5f}{f_str if si == 1 else ''}")
                moves_fuzzified += 1
                curr_x, curr_y = nx, ny
                continue

        curr_x, curr_y = nx, ny
        out_lines.append(ln)

    _write_gcode_output(src, dst, is_3mf, [(member, out_lines)])
    return {
        "operation": "fuzzy-band",
        "input": str(src),
        "output": str(dst),
        "z_range": [z_min, z_max],
        "amplitude_mm": amplitude_mm,
        "moves_fuzzified": moves_fuzzified,
    }


def main():
    parser = argparse.ArgumentParser(description="G-Code & .gcode.3mf Post-Processing Powerhouse (Bambu Lab P1S)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_brick = sub.add_parser("brick-layers", help="Apply interlocking BrickLayers to inner walls")
    p_brick.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_brick.add_argument("--out", default=None)
    p_brick.add_argument("--layer-height", type=float, default=0.20)
    p_brick.add_argument("--shift-ratio", type=float, default=0.50)
    p_brick.add_argument("--mult", type=float, default=1.04)
    p_brick.add_argument("--start-layer", type=int, default=2)

    p_rescue = sub.add_parser("layer-rescue", help="Create safe XY-only recovery print from measured Z")
    p_rescue.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_rescue.add_argument("--out", default=None)
    p_rescue.add_argument("--resume-z", type=float, required=True)
    p_rescue.add_argument("--safe-lift", type=float, default=5.0)

    p_pause = sub.add_parser("inject-pause", help="Insert M400 U1 pause at target Z")
    p_pause.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_pause.add_argument("--out", default=None)
    p_pause.add_argument("--z", type=float, required=True)
    p_pause.add_argument("--comment", default="Pause for embedded hardware")

    p_fuzzy = sub.add_parser("fuzzy-band", help="Apply outer-wall fuzzy skin only inside [z-min..z-max]")
    p_fuzzy.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_fuzzy.add_argument("--out", default=None)
    p_fuzzy.add_argument("--z-min", type=float, required=True)
    p_fuzzy.add_argument("--z-max", type=float, required=True)
    p_fuzzy.add_argument("--amp", type=float, default=0.25)
    p_fuzzy.add_argument("--dist", type=float, default=0.80)

    args = parser.parse_args()
    if args.cmd == "brick-layers":
        res = apply_brick_layers(args.input, args.out, args.layer_height, args.shift_ratio, args.mult, args.start_layer)
    elif args.cmd == "layer-rescue":
        res = create_layer_rescue(args.input, args.out, args.resume_z, args.safe_lift)
    elif args.cmd == "inject-pause":
        res = inject_pause_gcode(args.input, args.out, args.z, args.comment)
    elif args.cmd == "fuzzy-band":
        res = apply_fuzzy_band(args.input, args.out, args.z_min, args.z_max, args.amp, args.dist)
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
