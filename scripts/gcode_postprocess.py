"""
G-Code & .gcode.3mf Post-Processing Powerhouse (Bambu Lab P1S)
---------------------------------------------------------------
Precision G-code transformations supporting both raw .gcode and Bambu .gcode.3mf
(automatically updating Metadata/plate_*.gcode.md5 checksums inside .3mf archives):
1. apply_brick_layers       — Interlocking half-layer shifted inner perimeters (+Z tensile strength)
                              with optional non-planar sine-wave interlocking sparse infill.
2. apply_z_anti_aliasing    — Sub-layer Z Anti-Aliasing (ZAA) on shallow sloped outer walls to reduce stair-stepping.
3. apply_non_planar_ironing — Collision-checked low-flow contour ironing across gently sloped top surfaces.
4. create_layer_rescue      — Safe XY-only-homing print recovery from a measured failure Z height.
5. inject_pause_gcode       — Exact Z-height M400 U1 pause insertion for magnets/nuts.
6. apply_fuzzy_band         — Z-bounded outer-wall micro-texture (grip zones without ruining threads).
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
    sine_infill: bool = False,
    sine_wavelength_mm: float = 12.0,
    sine_amp_ratio: float = 0.35,
) -> tuple[list[str], dict]:
    preamble, layers = _split_lines_by_layer(lines)
    if not layers:
        return lines, {"layers_modified": 0, "loops_shifted": 0, "sine_infill_moves": 0}

    total_layers = len(layers)
    layers_modified = 0
    loops_shifted = 0
    sine_infill_moves = 0

    header_tags = [f"; BRICKLAYERS_APPLIED z_shift_ratio={z_shift_ratio} mult={extrusion_mult}"]
    if sine_infill:
        header_tags.append(f"; SINE_INFILL_APPLIED wavelength={sine_wavelength_mm} amp_ratio={sine_amp_ratio}")
    out_lines = header_tags + preamble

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
        sine_amp = round(min(0.45, max(0.05, float(sine_amp_ratio))) * l_lh, 3)
        phase_offset = math.pi if (idx % 2 == 1) else 0.0

        # Extract inner-wall spans & optional sparse-infill sine modulation
        new_layer_lines = []
        in_inner = False
        in_sparse_infill = False
        inner_buf = []
        curr_x = 0.0
        curr_y = 0.0
        sine_z_dirty = False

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
                if sine_z_dirty:
                    new_layer_lines.append(f"G1 Z{l_z:.3f} F3000 ; SineInfill restore Z")
                    sine_z_dirty = False
                in_inner = "inner wall" in low
                in_sparse_infill = sine_infill and ("sparse infill" in low)
                new_layer_lines.append(ln)
            elif in_inner:
                code = ln.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    curr_x = toks.get("X", curr_x)
                    curr_y = toks.get("Y", curr_y)
                inner_buf.append(ln)
            elif in_sparse_infill:
                code = ln.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    nx = toks.get("X", curr_x)
                    ny = toks.get("Y", curr_y)
                    ne = toks.get("E", 0.0)
                    nf = toks.get("F")
                    dx = nx - curr_x
                    dy = ny - curr_y
                    dist = math.hypot(dx, dy)
                    if gm.group(1) == "1" and ne > 0.0 and dist >= 2.0 and ("X" in toks or "Y" in toks):
                        n_seg = max(2, int(math.ceil(dist / 2.0)))
                        f_str = f" F{int(round(nf))}" if nf is not None else ""
                        wl = max(4.0, float(sine_wavelength_mm))
                        for si in range(1, n_seg + 1):
                            t = si / n_seg
                            px = curr_x + dx * t
                            py = curr_y + dy * t
                            dz = math.sin(2.0 * math.pi * ((px + py) / wl) + phase_offset) * sine_amp
                            pz = max(l_lh, l_z + dz)
                            new_layer_lines.append(
                                f"G1 X{px:.3f} Y{py:.3f} Z{pz:.3f} E{ne / n_seg:.5f}{f_str if si == 1 else ''}"
                            )
                        sine_z_dirty = True
                        sine_infill_moves += 1
                        curr_x, curr_y = nx, ny
                        continue
                    elif sine_z_dirty and (ne <= 0.0 or gm.group(1) == "0"):
                        new_layer_lines.append(f"G1 Z{l_z:.3f} F3000 ; SineInfill restore Z")
                        sine_z_dirty = False
                    curr_x, curr_y = nx, ny
                new_layer_lines.append(ln)
            else:
                code = ln.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    curr_x = toks.get("X", curr_x)
                    curr_y = toks.get("Y", curr_y)
                new_layer_lines.append(ln)

        if in_inner and inner_buf:
            flushed, sc = _flush_inner(inner_buf)
            new_layer_lines.extend(flushed)
            layer_shifts += sc
        if sine_z_dirty:
            new_layer_lines.append(f"G1 Z{l_z:.3f} F3000 ; SineInfill restore Z")

        if layer_shifts > 0 or sine_infill_moves > 0:
            layers_modified += 1
            loops_shifted += layer_shifts
        out_lines.extend(new_layer_lines)

    return out_lines, {
        "layers_modified": layers_modified,
        "loops_shifted": loops_shifted,
        "sine_infill_moves": sine_infill_moves,
    }


def apply_brick_layers(
    input_path: str,
    output_path: str = None,
    layer_height: float = 0.20,
    z_shift_ratio: float = 0.5,
    extrusion_mult: float = 1.04,
    start_layer: int = 2,
    sine_infill: bool = False,
    sine_wavelength_mm: float = 12.0,
    sine_amp_ratio: float = 0.35,
) -> dict:
    """Applies interlocking half-layer Z-offset to alternating inner perimeters (plus optional sine-wave sparse infill)."""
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
    tot_sine = 0
    for member, lines in plates:
        new_lines, st = _brick_process_plate(
            lines,
            layer_height,
            z_shift_ratio,
            extrusion_mult,
            start_layer,
            sine_infill=sine_infill,
            sine_wavelength_mm=sine_wavelength_mm,
            sine_amp_ratio=sine_amp_ratio,
        )
        processed.append((member, new_lines))
        tot_layers += st["layers_modified"]
        tot_loops += st["loops_shifted"]
        tot_sine += st["sine_infill_moves"]

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "brick-layers",
        "input": str(src),
        "output": str(dst),
        "layers_modified": tot_layers,
        "loops_shifted": tot_loops,
        "sine_infill": sine_infill,
        "sine_infill_moves": tot_sine,
        "z_shift_ratio": z_shift_ratio,
        "extrusion_mult": extrusion_mult,
    }


def _collect_feature_xy_points(lines: list[str], feature_substrs: tuple[str, ...]) -> list[tuple[float, float]]:
    """Collects extruded XY endpoints inside matching '; FEATURE:' sections of one layer."""
    pts = []
    in_feat = False
    cx = cy = 0.0
    for ln in lines:
        st = ln.strip()
        if st.startswith(";"):
            low = st.lower()
            if low.startswith("; feature:"):
                in_feat = any(s in low for s in feature_substrs)
            continue
        code = st.split(";", 1)[0].strip()
        gm = G_XY_RE.match(code)
        if not gm:
            continue
        toks = _parse_g_tokens(gm.group(2))
        nx = toks.get("X", cx)
        ny = toks.get("Y", cy)
        if in_feat and gm.group(1) == "1" and toks.get("E", 0.0) > 0.0 and ("X" in toks or "Y" in toks):
            pts.append((nx, ny))
        cx, cy = nx, ny
    return pts


def apply_z_anti_aliasing(
    input_path: str,
    output_path: str = None,
    layer_height: float = 0.20,
    max_slope_deg: float = 38.0,
    max_z_offset_ratio: float = 0.35,
    segment_mm: float = 1.5,
) -> dict:
    """
    Applies sub-layer Z Anti-Aliasing (ZAA) to gently sloped outer walls by smoothly ramping Z
    within [z - ratio*lh, z + ratio*lh] where adjacent layers recede horizontally, adjusting E
    proportionally to keep bead cross-section exact and restoring nominal Z before travel moves.
    """
    import numpy as np
    from scipy.spatial import cKDTree

    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_zaa{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    max_ratio = max(0.05, min(0.45, float(max_z_offset_ratio)))
    slope_tan = math.tan(math.radians(max(5.0, min(60.0, float(max_slope_deg)))))

    processed = []
    tot_layers = 0
    tot_moves = 0

    for member, lines in plates:
        preamble, layers = _split_lines_by_layer(lines)
        if len(layers) < 3:
            processed.append((member, lines))
            continue

        outer_pts_per_layer = [_collect_feature_xy_points(lyr["lines"], ("outer wall",)) for lyr in layers]
        trees = [cKDTree(np.asarray(pts, dtype=np.float64)) if len(pts) >= 2 else None for pts in outer_pts_per_layer]

        out_lines = [f"; ZAA_APPLIED max_slope_deg={max_slope_deg} max_z_offset_ratio={max_ratio}"] + preamble
        for idx, lyr in enumerate(layers):
            l_lines = lyr["lines"]
            l_z = lyr["z"]
            l_lh = lyr["lh"] or layer_height
            next_tree = trees[idx + 1] if idx + 1 < len(trees) else None
            if idx < 1 or l_z is None or next_tree is None:
                out_lines.extend(l_lines)
                continue

            min_step = l_lh / max(slope_tan, 0.1)
            max_step = max(min_step * 4.0, l_lh * 8.0)
            max_dz = round(l_lh * max_ratio, 3)

            in_outer = False
            z_dirty = False
            cx = cy = 0.0
            layer_moves = 0
            new_l = []

            for ln in l_lines:
                st = ln.strip()
                if st.startswith(";"):
                    low = st.lower()
                    if low.startswith("; feature:"):
                        if z_dirty:
                            new_l.append(f"G1 Z{l_z:.3f} F3000 ; ZAA restore Z")
                            z_dirty = False
                        in_outer = "outer wall" in low
                    new_l.append(ln)
                    continue

                code = st.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                if not gm:
                    new_l.append(ln)
                    continue

                toks = _parse_g_tokens(gm.group(2))
                nx = toks.get("X", cx)
                ny = toks.get("Y", cy)
                ne = toks.get("E", 0.0)
                nf = toks.get("F")
                dx = nx - cx
                dy = ny - cy
                dist = math.hypot(dx, dy)

                if in_outer and gm.group(1) == "1" and ne > 0.0 and dist > 0.2 and ("X" in toks or "Y" in toks):
                    n_seg = max(1, int(math.ceil(dist / max(segment_mm, 0.5))))
                    f_str = f" F{int(round(nf))}" if nf is not None else ""
                    emitted_mod = False
                    seg_lines = []
                    for si in range(1, n_seg + 1):
                        t = si / n_seg
                        px = cx + dx * t
                        py = cy + dy * t
                        d_next, _ = next_tree.query([px, py])
                        if min_step <= d_next <= max_step:
                            # Smoothly ease Z upward toward next layer on shallow terraces
                            frac = min(1.0, (d_next - min_step) / max(max_step - min_step, 1e-3))
                            dz = round(max_dz * (0.25 + 0.75 * frac), 3)
                            emitted_mod = True
                        else:
                            dz = 0.0
                        pz = max(l_lh, l_z + dz)
                        e_seg = (ne / n_seg) * (1.0 + (dz / max(l_lh, 0.05)))
                        seg_lines.append(
                            f"G1 X{px:.3f} Y{py:.3f} Z{pz:.3f} E{e_seg:.5f}{f_str if si == 1 else ''}"
                        )
                    if emitted_mod:
                        new_l.extend(seg_lines)
                        z_dirty = True
                        layer_moves += 1
                        cx, cy = nx, ny
                        continue
                elif z_dirty and (ne <= 0.0 or gm.group(1) == "0"):
                    new_l.append(f"G1 Z{l_z:.3f} F3000 ; ZAA restore Z")
                    z_dirty = False

                cx, cy = nx, ny
                new_l.append(ln)

            if z_dirty:
                new_l.append(f"G1 Z{l_z:.3f} F3000 ; ZAA restore Z")
            if layer_moves > 0:
                tot_layers += 1
                tot_moves += layer_moves
            out_lines.extend(new_l)

        processed.append((member, out_lines))

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "zaa",
        "input": str(src),
        "output": str(dst),
        "layers_modified": tot_layers,
        "moves_antialiased": tot_moves,
        "max_slope_deg": max_slope_deg,
        "max_z_offset_ratio": max_ratio,
    }


def apply_non_planar_ironing(
    input_path: str,
    output_path: str = None,
    max_slope_deg: float = 20.0,
    spacing_mm: float = 0.25,
    ironing_speed_mm_s: float = 25.0,
    flow_ratio: float = 0.10,
    nozzle_clearance_mm: float = 8.0,
    grid_step_mm: float = 0.50,
) -> dict:
    """
    Appends a collision-checked, low-flow non-planar ironing pass across gently sloped exposed top
    surfaces (<= max_slope_deg, strictly guarded by P1S toolhead clearance radius) before end park.
    """
    import numpy as np

    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_npiron{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    max_slope_tan = math.tan(math.radians(max(3.0, min(28.0, float(max_slope_deg)))))
    processed = []
    tot_passes = 0
    tot_points = 0

    for member, lines in plates:
        preamble, layers = _split_lines_by_layer(lines)
        if not layers:
            processed.append((member, lines))
            continue

        # Build exposed heightmap Z(x, y) over all extruded top/wall points
        all_xyz = []
        top_xy = set()
        step = max(0.25, float(grid_step_mm))
        for lyr in layers:
            lz = lyr["z"]
            if lz is None:
                continue
            in_top = False
            cx = cy = 0.0
            for ln in lyr["lines"]:
                st = ln.strip()
                if st.startswith(";"):
                    low = st.lower()
                    if low.startswith("; feature:"):
                        in_top = "top surface" in low
                    continue
                code = st.split(";", 1)[0].strip()
                gm = G_XY_RE.match(code)
                if not gm:
                    continue
                toks = _parse_g_tokens(gm.group(2))
                nx = toks.get("X", cx)
                ny = toks.get("Y", cy)
                if gm.group(1) == "1" and toks.get("E", 0.0) > 0.0 and ("X" in toks or "Y" in toks):
                    all_xyz.append((nx, ny, lz))
                    if in_top:
                        top_xy.add((int(round(nx / step)), int(round(ny / step))))
                cx, cy = nx, ny

        if len(all_xyz) < 4 or not top_xy:
            processed.append((member, lines))
            continue

        z_map: dict[tuple[int, int], float] = {}
        for x, y, z in all_xyz:
            key = (int(round(x / step)), int(round(y / step)))
            if key not in z_map or z > z_map[key]:
                z_map[key] = z

        # Filter exposed top-surface cells with safe local gradient and P1S nozzle shroud clearance
        rad_cells = max(1, int(math.ceil(nozzle_clearance_mm / step)))
        all_keys = list(z_map.keys())
        all_coords = np.asarray([[k[0] * step, k[1] * step] for k in all_keys], dtype=np.float64)
        all_zvals = np.asarray([z_map[k] for k in all_keys], dtype=np.float64)

        safe_rows: dict[int, list[tuple[float, float, float]]] = {}
        for gx, gy in sorted(top_xy):
            if (gx, gy) not in z_map:
                continue
            z0 = z_map[(gx, gy)]
            # Local gradient check
            z_l = z_map.get((gx - 1, gy), z0)
            z_r = z_map.get((gx + 1, gy), z0)
            z_d = z_map.get((gx, gy - 1), z0)
            z_u = z_map.get((gx, gy + 1), z0)
            grad = math.hypot((z_r - z_l) / (2.0 * step), (z_u - z_d) / (2.0 * step))
            if grad > max_slope_tan:
                continue
            # Clearance check against taller walls inside nozzle shroud radius
            x0, y0 = gx * step, gy * step
            dx = all_coords[:, 0] - x0
            dy = all_coords[:, 1] - y0
            d2 = dx * dx + dy * dy
            near = (d2 > 1e-6) & (d2 <= float(nozzle_clearance_mm) ** 2)
            if np.any(near):
                dists = np.sqrt(d2[near])
                dz_above = all_zvals[near] - z0
                # P1S fan shroud clearance: forbid any nearby point rising steeper than max_slope_tan + 0.15 mm
                if np.any(dz_above > dists * max_slope_tan + 0.15):
                    continue
            row_idx = int(round(y0 / max(spacing_mm, 0.15)))
            safe_rows.setdefault(row_idx, []).append((x0, y0, z0))

        iron_lines = []
        max_z = float(np.max(all_zvals))
        feed = int(round(max(5.0, float(ironing_speed_mm_s)) * 60.0))
        # Volumetric E per mm for thin ironing film (0.4 mm * 0.05 mm * flow / 2.4053 mm^2 filament area)
        e_per_mm = (0.42 * 0.15 * max(0.02, min(0.25, float(flow_ratio)))) / 2.4053

        sorted_rows = sorted(safe_rows.keys())
        for r_i, rk in enumerate(sorted_rows):
            pts = sorted(safe_rows[rk], key=lambda p: p[0], reverse=(r_i % 2 == 1))
            if len(pts) < 2:
                continue
            x_s, y_s, z_s = pts[0]
            iron_lines.append(f"G0 Z{min(250.0, max(max_z + 1.5, z_s + 1.5)):.3f} F6000")
            iron_lines.append(f"G0 X{x_s:.3f} Y{y_s:.3f} F9000")
            iron_lines.append(f"G1 Z{z_s:.3f} F1200")
            px, py = x_s, y_s
            for nx, ny, nz in pts[1:]:
                seg_d = math.hypot(nx - px, ny - py)
                if seg_d > step * 2.5:
                    iron_lines.append(f"G0 Z{min(250.0, max(max_z + 1.5, nz + 1.5)):.3f} F6000")
                    iron_lines.append(f"G0 X{nx:.3f} Y{ny:.3f} F9000")
                    iron_lines.append(f"G1 Z{nz:.3f} F1200")
                else:
                    iron_lines.append(f"G1 X{nx:.3f} Y{ny:.3f} Z{nz:.3f} E{seg_d * e_per_mm:.5f} F{feed}")
                    tot_points += 1
                px, py = nx, ny
            tot_passes += 1

        if not iron_lines:
            processed.append((member, lines))
            continue

        # Inject right before end G-code marker (or end of last layer)
        body = list(preamble)
        for lyr in layers:
            body.extend(lyr["lines"])

        insert_idx = len(body)
        for bi in range(len(body) - 1, -1, -1):
            low = body[bi].strip().lower()
            if "executable_block_end" in low or "machine_end_gcode" in low or low.startswith("; end gcode"):
                insert_idx = bi
                break

        iron_block = [
            f"; NON_PLANAR_IRONING_APPLIED max_slope_deg={max_slope_deg} spacing={spacing_mm} flow={flow_ratio}",
            "; FEATURE: Ironing",
            "M83 ; relative extrusion for non-planar ironing",
            *iron_lines,
            f"G0 Z{min(250.0, max_z + 2.0):.3f} F6000 ; safe lift after non-planar ironing",
        ]
        out_lines = [f"; NON_PLANAR_IRONING_APPLIED passes={tot_passes}"] + body[:insert_idx] + iron_block + body[insert_idx:]
        processed.append((member, out_lines))

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "non-planar-ironing",
        "input": str(src),
        "output": str(dst),
        "ironing_passes": tot_passes,
        "ironing_points": tot_points,
        "max_slope_deg": max_slope_deg,
        "nozzle_clearance_mm": nozzle_clearance_mm,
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

    p_brick = sub.add_parser("brick-layers", help="Apply interlocking BrickLayers to inner walls (+ optional sine-wave infill)")
    p_brick.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_brick.add_argument("--out", default=None)
    p_brick.add_argument("--layer-height", type=float, default=0.20)
    p_brick.add_argument("--shift-ratio", type=float, default=0.50)
    p_brick.add_argument("--mult", type=float, default=1.04)
    p_brick.add_argument("--start-layer", type=int, default=2)
    p_brick.add_argument("--sine-infill", action="store_true", help="Also modulate sparse infill with alternating sine-wave Z interlock")
    p_brick.add_argument("--sine-wavelength", type=float, default=12.0)
    p_brick.add_argument("--sine-amp-ratio", type=float, default=0.35)

    p_zaa = sub.add_parser("zaa", help="Apply sub-layer Z Anti-Aliasing (ZAA) to shallow sloped outer walls")
    p_zaa.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_zaa.add_argument("--out", default=None)
    p_zaa.add_argument("--layer-height", type=float, default=0.20)
    p_zaa.add_argument("--max-slope", type=float, default=38.0)
    p_zaa.add_argument("--max-offset-ratio", type=float, default=0.35)
    p_zaa.add_argument("--segment-mm", type=float, default=1.5)

    p_npi = sub.add_parser("non-planar-ironing", help="Append collision-checked non-planar contour ironing for sloped top surfaces")
    p_npi.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_npi.add_argument("--out", default=None)
    p_npi.add_argument("--max-slope", type=float, default=20.0)
    p_npi.add_argument("--spacing", type=float, default=0.25)
    p_npi.add_argument("--speed", type=float, default=25.0)
    p_npi.add_argument("--flow", type=float, default=0.10)
    p_npi.add_argument("--clearance", type=float, default=8.0)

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
        res = apply_brick_layers(
            args.input,
            args.out,
            args.layer_height,
            args.shift_ratio,
            args.mult,
            args.start_layer,
            sine_infill=args.sine_infill,
            sine_wavelength_mm=args.sine_wavelength,
            sine_amp_ratio=args.sine_amp_ratio,
        )
    elif args.cmd == "zaa":
        res = apply_z_anti_aliasing(
            args.input,
            args.out,
            args.layer_height,
            args.max_slope,
            args.max_offset_ratio,
            args.segment_mm,
        )
    elif args.cmd == "non-planar-ironing":
        res = apply_non_planar_ironing(
            args.input,
            args.out,
            args.max_slope,
            args.spacing,
            args.speed,
            args.flow,
            args.clearance,
        )
    elif args.cmd == "layer-rescue":
        res = create_layer_rescue(args.input, args.out, args.resume_z, args.safe_lift)
    elif args.cmd == "inject-pause":
        res = inject_pause_gcode(args.input, args.out, args.z, args.comment)
    elif args.cmd == "fuzzy-band":
        res = apply_fuzzy_band(args.input, args.out, args.z_min, args.z_max, args.amp, args.dist)
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
