"""
Arc-Safe G-Code & .gcode.3mf Post-Processing Engine (Bambu Lab P1S)
--------------------------------------------------------------------
Safe, stateful G-code transformations supporting raw .gcode and multi-plate Bambu .gcode.3mf
(updating Metadata/plate_*.gcode.md5 with Bambu Studio native UPPERCASE MD5 via atomic os.replace):
- Automatically linearizes extruding G2/G3 arcs (preserving Spiral Lift Z-hops) so XY never desyncs.
- Enforces M83 relative extrusion safety (rejects M82 absolute extrusion rather than corrupting E).
- Preserves modal feedrate (F) across every Z-shift/restore move.
- Anchors non-planar ironing strictly BEFORE '; MACHINE_END_GCODE_START' (while hot & loaded).
- Rasterizes full segments (excluding supports/wipe towers) for collision checks and sign-checked ZAA.
- Keeps layer-rescue priming outside the 18x28 mm cutter zone and moves XY BEFORE descending Z.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import zipfile
from pathlib import Path

E_TOKEN_RE = re.compile(r"\bE(-?[0-9]*\.?[0-9]+)")
G_MOVE_RE = re.compile(r"^G([0123])\s+(.+)$")


def _load_gcode_source(input_path: Path) -> tuple[bool, list[tuple[str, list[str]]]]:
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
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not is_3mf:
        _, lines = processed_plates[0]
        tmp_txt = output_path.with_name(f"{output_path.stem}.{os.getpid()}.tmp")
        try:
            tmp_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp_txt, output_path)
        except Exception:
            tmp_txt.unlink(missing_ok=True)
            raise
        return

    plate_bytes = {}
    plate_md5 = {}
    for member, lines in processed_plates:
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        plate_bytes[member] = payload
        # Bambu Studio 2.9.2 writes UPPERCASE MD5 hex inside Metadata/plate_*.gcode.md5
        plate_md5[f"{member}.md5"] = hashlib.md5(payload).hexdigest().upper().encode("ascii")

    tmp_zip = output_path.with_name(f"{output_path.stem}.{os.getpid()}.post.tmp.zip")
    try:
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
        os.replace(tmp_zip, output_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise


def _parse_g_tokens(params: str) -> dict[str, float]:
    vals: dict[str, float] = {}
    for tok in params.split():
        if not tok or tok[0] == ";":
            break
        k = tok[0].upper()
        try:
            vals[k] = float(tok[1:])
        except ValueError:
            continue
    return vals


def _assert_relative_extrusion(lines: list[str], op_name: str) -> None:
    """Rejects M82 absolute extrusion in geometry-modifying passes rather than corrupting E."""
    rel = True
    for raw in lines:
        code = raw.split(";", 1)[0].strip().upper()
        if code.startswith("M82"):
            rel = False
        elif code.startswith("M83"):
            rel = True
        elif raw.strip().lower().startswith("; change_layer"):
            if not rel:
                raise ValueError(
                    f"{op_name} requires M83 relative extrusion (found M82 absolute extrusion before print body)."
                )
            return


def _linearize_extruding_arcs(lines: list[str], chord_mm: float = 0.5) -> tuple[list[str], int]:
    """
    Converts extruding planar G2/G3 arcs (E > 0) into short G1 chords with exact proportional E,
    while keeping non-extruding Spiral Lift Z-hop arcs untouched and maintaining accurate XY state.
    """
    out: list[str] = []
    cx = cy = 0.0
    converted = 0
    for ln in lines:
        st = ln.strip()
        if not st or st.startswith(";"):
            out.append(ln)
            continue
        code = st.split(";", 1)[0].strip()
        gm = G_MOVE_RE.match(code)
        if not gm:
            out.append(ln)
            continue
        g_num = gm.group(1)
        toks = _parse_g_tokens(gm.group(2))
        nx = toks.get("X", cx)
        ny = toks.get("Y", cy)
        ne = toks.get("E", 0.0)
        nf = toks.get("F")
        nz = toks.get("Z")

        if g_num in ("2", "3") and ne > 0.0 and ("I" in toks or "J" in toks) and "P" not in toks:
            i_off = toks.get("I", 0.0)
            j_off = toks.get("J", 0.0)
            ax = cx + i_off
            ay = cy + j_off
            r = math.hypot(i_off, j_off)
            if r > 1e-5:
                a0 = math.atan2(cy - ay, cx - ax)
                a1 = math.atan2(ny - ay, nx - ax)
                if g_num == "2":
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
                n_seg = max(2, int(math.ceil(arc_len / max(chord_mm, 0.2))))
                e_seg = ne / n_seg
                f_str = f" F{int(round(nf))}" if nf is not None else ""
                z_str = f" Z{nz:.3f}" if nz is not None else ""
                for k in range(1, n_seg + 1):
                    if k == n_seg:
                        px, py = nx, ny
                    else:
                        ang = a0 + delta * (k / n_seg)
                        px = ax + r * math.cos(ang)
                        py = ay + r * math.sin(ang)
                    out.append(f"G1 X{px:.3f} Y{py:.3f}{z_str if k == 1 else ''} E{e_seg:.5f}{f_str if k == 1 else ''}")
                cx, cy = nx, ny
                converted += 1
                continue

        cx, cy = nx, ny
        out.append(ln)
    return out, converted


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


def _emit_z_move_preserve_feed(target_z: float, modal_feed: float, comment: str) -> list[str]:
    """Moves Z at safe 50 mm/s (F3000) and immediately restores the previous modal feedrate."""
    lines = [f"G1 Z{target_z:.3f} F3000 ; {comment}"]
    if abs(modal_feed - 3000.0) > 1.0:
        lines.append(f"G1 F{int(round(modal_feed))} ; restore modal feedrate")
    return lines


def _brick_process_plate(
    lines: list[str],
    default_lh: float,
    z_shift_ratio: float,
    extrusion_mult: float,
    start_layer: int,
    sine_infill: bool = False,
    sine_wavelength_mm: float = 12.0,
    sine_amp_ratio: float = 0.22,
) -> tuple[list[str], dict]:
    _assert_relative_extrusion(lines, "brick-layers")
    lines, arcs_linearized = _linearize_extruding_arcs(lines, chord_mm=0.5)
    preamble, layers = _split_lines_by_layer(lines)
    if not layers:
        return lines, {"layers_modified": 0, "loops_shifted": 0, "sine_infill_moves": 0, "arcs_linearized": arcs_linearized}

    total_layers = len(layers)
    layers_modified = 0
    loops_shifted = 0
    sine_infill_moves = 0
    # Clamp sine amplitude to <= 0.25*lh so opposite-phase min clearance stays >= 0.50*lh (never nozzle-gouging!)
    clamped_amp_ratio = min(0.25, max(0.05, float(sine_amp_ratio)))

    header_tags = [f"; BRICKLAYERS_APPLIED z_shift_ratio={z_shift_ratio} mult={extrusion_mult}"]
    if sine_infill:
        header_tags.append(f"; SINE_INFILL_APPLIED wavelength={sine_wavelength_mm} amp_ratio={clamped_amp_ratio}")
    out_lines = header_tags + preamble

    # Persistent modal state across layers (never reset curr_x/curr_y to 0.0!)
    curr_x = 0.0
    curr_y = 0.0
    modal_feed = 3000.0
    for ln in preamble:
        code = ln.split(";", 1)[0].strip()
        gm = G_MOVE_RE.match(code)
        if gm:
            t = _parse_g_tokens(gm.group(2))
            curr_x = t.get("X", curr_x)
            curr_y = t.get("Y", curr_y)
            if t.get("F", 0.0) > 0:
                modal_feed = t["F"]

    prev_layer_was_bricked = False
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
            for ln in l_lines:
                code = ln.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if gm:
                    t = _parse_g_tokens(gm.group(2))
                    curr_x = t.get("X", curr_x)
                    curr_y = t.get("Y", curr_y)
                    if t.get("F", 0.0) > 0:
                        modal_feed = t["F"]
            out_lines.extend(l_lines)
            prev_layer_was_bricked = False
            continue

        z_shift = round(l_lh * z_shift_ratio, 3)
        shifted_z = round(l_z + z_shift, 3)
        # First bricked layer prints at z + z_shift above previous unshifted layer -> scale E proportionally
        eff_mult = extrusion_mult if prev_layer_was_bricked else max(extrusion_mult, round(1.0 + z_shift_ratio * 0.6, 3))
        sine_amp = round(clamped_amp_ratio * l_lh, 3)
        phase_offset = math.pi if (idx % 2 == 1) else 0.0

        new_layer_lines: list[str] = []
        in_inner = False
        in_sparse_infill = False
        inner_buf: list[str] = []
        sine_z_dirty = False
        layer_shifts = 0
        layer_sine_moves = 0

        def _flush_inner(buf: list[str], start_feed: float) -> tuple[list[str], int, float]:
            """
            Segments inner-wall lines into true loops without letting M73/M204/M106/G1 F
            split a perimeter mid-extrusion. Restores modal feedrate & restores Z AFTER retract.
            """
            segments: list[tuple[str, list[str]]] = []
            curr_seg: list[str] = []
            curr_extruding = False
            for bl in buf:
                code = bl.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                is_xy_extrude = False
                is_travel_or_retract = False
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    ne = toks.get("E", 0.0)
                    has_xy = ("X" in toks or "Y" in toks)
                    if gm.group(1) == "1" and ne > 0.0 and has_xy:
                        is_xy_extrude = True
                    elif gm.group(1) == "0" or (has_xy and ne <= 0.0) or ne < 0.0:
                        is_travel_or_retract = True

                if is_xy_extrude and not curr_extruding:
                    if curr_seg:
                        segments.append(("travel", curr_seg))
                    curr_seg = [bl]
                    curr_extruding = True
                elif is_travel_or_retract and curr_extruding:
                    segments.append(("loop", curr_seg))
                    curr_seg = [bl]
                    curr_extruding = False
                else:
                    curr_seg.append(bl)
            if curr_seg:
                segments.append(("loop" if curr_extruding else "travel", curr_seg))

            f_track = start_feed
            loop_count = sum(1 for kind, _ in segments if kind == "loop")
            if loop_count < 2:
                for bl in buf:
                    gm = G_MOVE_RE.match(bl.split(";", 1)[0].strip())
                    if gm:
                        tf = _parse_g_tokens(gm.group(2)).get("F", 0.0)
                        if tf > 0:
                            f_track = tf
                return buf, 0, f_track

            res_buf: list[str] = []
            loop_idx = 0
            shifted_here = 0
            z_is_raised = False
            for kind, seg in segments:
                if kind == "loop":
                    if loop_idx % 2 == 1:
                        if not z_is_raised:
                            res_buf.extend(_emit_z_move_preserve_feed(shifted_z, f_track, f"BrickLayers shift +{z_shift:.3f}"))
                            z_is_raised = True
                        for sl in seg:
                            gm = G_MOVE_RE.match(sl.split(";", 1)[0].strip())
                            if gm:
                                tf = _parse_g_tokens(gm.group(2)).get("F", 0.0)
                                if tf > 0:
                                    f_track = tf
                            res_buf.append(_scale_e_in_line(sl, eff_mult))
                        shifted_here += 1
                    else:
                        if z_is_raised:
                            res_buf.extend(_emit_z_move_preserve_feed(l_z, f_track, "BrickLayers restore Z"))
                            z_is_raised = False
                        for sl in seg:
                            gm = G_MOVE_RE.match(sl.split(";", 1)[0].strip())
                            if gm:
                                tf = _parse_g_tokens(gm.group(2)).get("F", 0.0)
                                if tf > 0:
                                    f_track = tf
                            res_buf.append(sl)
                    loop_idx += 1
                else:
                    # Emit any initial retraction move BEFORE dropping Z back down!
                    emitted_restore = False
                    for sl in seg:
                        code = sl.split(";", 1)[0].strip()
                        gm = G_MOVE_RE.match(code)
                        toks = _parse_g_tokens(gm.group(2)) if gm else {}
                        if toks.get("F", 0.0) > 0:
                            f_track = toks["F"]
                        if z_is_raised and not emitted_restore and toks.get("E", 0.0) < 0.0 and "X" not in toks and "Y" not in toks:
                            res_buf.append(sl)
                            res_buf.extend(_emit_z_move_preserve_feed(l_z, f_track, "BrickLayers restore Z after retract"))
                            z_is_raised = False
                            emitted_restore = True
                            continue
                        if z_is_raised and not emitted_restore and ("X" in toks or "Y" in toks):
                            res_buf.extend(_emit_z_move_preserve_feed(l_z, f_track, "BrickLayers restore Z"))
                            z_is_raised = False
                            emitted_restore = True
                        res_buf.append(sl)
            if z_is_raised:
                res_buf.extend(_emit_z_move_preserve_feed(l_z, f_track, "BrickLayers restore Z"))
            return res_buf, shifted_here, f_track

        infill_arc_s = 0.0
        for ln in l_lines:
            low = ln.strip().lower()
            if low.startswith("; feature:"):
                if in_inner:
                    flushed, sc, modal_feed = _flush_inner(inner_buf, modal_feed)
                    new_layer_lines.extend(flushed)
                    layer_shifts += sc
                    inner_buf = []
                if sine_z_dirty:
                    new_layer_lines.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "SineInfill restore Z"))
                    sine_z_dirty = False
                in_inner = "inner wall" in low
                in_sparse_infill = sine_infill and ("sparse infill" in low)
                infill_arc_s = 0.0
                new_layer_lines.append(ln)
            elif in_inner:
                code = ln.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    curr_x = toks.get("X", curr_x)
                    curr_y = toks.get("Y", curr_y)
                inner_buf.append(ln)
            elif in_sparse_infill:
                code = ln.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    nx = toks.get("X", curr_x)
                    ny = toks.get("Y", curr_y)
                    ne = toks.get("E", 0.0)
                    nf = toks.get("F")
                    if nf is not None and nf > 0:
                        modal_feed = nf
                    dx = nx - curr_x
                    dy = ny - curr_y
                    dist = math.hypot(dx, dy)
                    if gm.group(1) == "1" and ne > 0.0 and dist >= 1.5 and ("X" in toks or "Y" in toks):
                        n_seg = max(2, int(math.ceil(dist / 2.0)))
                        f_str = f" F{int(round(nf))}" if nf is not None else ""
                        wl = max(4.0, float(sine_wavelength_mm))
                        # Path-length phase works at ALL infill angles (including -45 deg!)
                        for si in range(1, n_seg + 1):
                            t = si / n_seg
                            px = curr_x + dx * t
                            py = curr_y + dy * t
                            s_pos = infill_arc_s + dist * t
                            dz = math.sin(2.0 * math.pi * (s_pos / wl) + phase_offset) * sine_amp
                            pz = max(l_lh, l_z + dz)
                            # Scale E proportionally to local height so min clearance never over-extrudes
                            e_seg = (ne / n_seg) * max(0.55, 1.0 + (dz / max(l_lh, 0.05)))
                            new_layer_lines.append(
                                f"G1 X{px:.3f} Y{py:.3f} Z{pz:.3f} E{e_seg:.5f}{f_str if si == 1 else ''}"
                            )
                        infill_arc_s += dist
                        sine_z_dirty = True
                        layer_sine_moves += 1
                        sine_infill_moves += 1
                        curr_x, curr_y = nx, ny
                        continue
                    elif sine_z_dirty and (ne <= 0.0 or gm.group(1) == "0"):
                        new_layer_lines.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "SineInfill restore Z"))
                        sine_z_dirty = False
                        infill_arc_s = 0.0
                    curr_x, curr_y = nx, ny
                new_layer_lines.append(ln)
            else:
                code = ln.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if gm:
                    toks = _parse_g_tokens(gm.group(2))
                    curr_x = toks.get("X", curr_x)
                    curr_y = toks.get("Y", curr_y)
                    if toks.get("F", 0.0) > 0:
                        modal_feed = toks["F"]
                new_layer_lines.append(ln)

        if in_inner and inner_buf:
            flushed, sc, modal_feed = _flush_inner(inner_buf, modal_feed)
            new_layer_lines.extend(flushed)
            layer_shifts += sc
        if sine_z_dirty:
            new_layer_lines.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "SineInfill restore Z"))

        if layer_shifts > 0 or layer_sine_moves > 0:
            layers_modified += 1
            loops_shifted += layer_shifts
        prev_layer_was_bricked = layer_shifts > 0
        out_lines.extend(new_layer_lines)

    return out_lines, {
        "layers_modified": layers_modified,
        "loops_shifted": loops_shifted,
        "sine_infill_moves": sine_infill_moves,
        "arcs_linearized": arcs_linearized,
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
    sine_amp_ratio: float = 0.22,
) -> dict:
    if not (0.05 <= z_shift_ratio <= 0.75):
        raise ValueError(f"z_shift_ratio must be in [0.05, 0.75], got {z_shift_ratio}")
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_brick{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    processed = []
    tot_layers = tot_loops = tot_sine = tot_arcs = 0
    for member, lines in plates:
        new_lines, st = _brick_process_plate(
            lines, layer_height, z_shift_ratio, extrusion_mult, start_layer,
            sine_infill=sine_infill, sine_wavelength_mm=sine_wavelength_mm, sine_amp_ratio=sine_amp_ratio,
        )
        processed.append((member, new_lines))
        tot_layers += st["layers_modified"]
        tot_loops += st["loops_shifted"]
        tot_sine += st["sine_infill_moves"]
        tot_arcs += st["arcs_linearized"]

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "brick-layers",
        "input": str(src),
        "output": str(dst),
        "layers_modified": tot_layers,
        "loops_shifted": tot_loops,
        "sine_infill": sine_infill,
        "sine_infill_moves": tot_sine,
        "arcs_linearized": tot_arcs,
        "z_shift_ratio": z_shift_ratio,
        "extrusion_mult": extrusion_mult,
    }


def _collect_feature_segment_points(
    lines: list[str],
    feature_substrs: tuple[str, ...],
    start_xy: tuple[float, float] = (0.0, 0.0),
    sample_step_mm: float = 0.5,
) -> tuple[list[tuple[float, float]], tuple[float, float]]:
    """Collects densely sampled points along extruded segments inside matching '; FEATURE:' sections."""
    pts: list[tuple[float, float]] = []
    in_feat = False
    cx, cy = start_xy
    for ln in lines:
        st = ln.strip()
        if st.startswith(";"):
            low = st.lower()
            if low.startswith("; feature:"):
                in_feat = any(s in low for s in feature_substrs)
            continue
        code = st.split(";", 1)[0].strip()
        gm = G_MOVE_RE.match(code)
        if not gm:
            continue
        toks = _parse_g_tokens(gm.group(2))
        nx = toks.get("X", cx)
        ny = toks.get("Y", cy)
        if in_feat and gm.group(1) == "1" and toks.get("E", 0.0) > 0.0 and ("X" in toks or "Y" in toks):
            dist = math.hypot(nx - cx, ny - cy)
            n_seg = max(1, int(math.ceil(dist / max(sample_step_mm, 0.2))))
            for k in range(n_seg + 1):
                t = k / n_seg
                pts.append((cx + (nx - cx) * t, cy + (ny - cy) * t))
        cx, cy = nx, ny
    return pts, (cx, cy)


def apply_z_anti_aliasing(
    input_path: str,
    output_path: str = None,
    layer_height: float = 0.20,
    max_slope_deg: float = 38.0,
    max_z_offset_ratio: float = 0.25,
    segment_mm: float = 1.5,
) -> dict:
    """
    Applies sign-checked sub-layer Z Anti-Aliasing (ZAA) strictly to inward-receding
    shallow top slopes (never lifts outward overhangs into mid-air!), using dense
    segment sampling, arc linearization, and modal feedrate preservation.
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
    max_ratio = max(0.05, min(0.35, float(max_z_offset_ratio)))
    slope_tan = math.tan(math.radians(max(5.0, min(60.0, float(max_slope_deg)))))

    processed = []
    tot_layers = tot_moves = tot_arcs = 0

    for member, raw_lines in plates:
        _assert_relative_extrusion(raw_lines, "zaa")
        lines, arcs_lin = _linearize_extruding_arcs(raw_lines, chord_mm=0.5)
        tot_arcs += arcs_lin
        preamble, layers = _split_lines_by_layer(lines)
        if len(layers) < 3:
            processed.append((member, lines))
            continue

        # Collect dense sampled outer-wall points + per-layer XY centroids for inward/outward sign check
        outer_pts_per_layer: list[list[tuple[float, float]]] = []
        centroids: list[tuple[float, float] | None] = []
        xy_cur = (0.0, 0.0)
        for lyr in layers:
            pts, xy_cur = _collect_feature_segment_points(lyr["lines"], ("outer wall",), xy_cur, sample_step_mm=0.5)
            outer_pts_per_layer.append(pts)
            if pts:
                arr = np.asarray(pts, dtype=np.float64)
                centroids.append((float(arr[:, 0].mean()), float(arr[:, 1].mean())))
            else:
                centroids.append(None)

        trees = [cKDTree(np.asarray(pts, dtype=np.float64)) if len(pts) >= 2 else None for pts in outer_pts_per_layer]
        arrs = [np.asarray(pts, dtype=np.float64) if len(pts) >= 2 else None for pts in outer_pts_per_layer]

        out_lines = [f"; ZAA_APPLIED max_slope_deg={max_slope_deg} max_z_offset_ratio={max_ratio}"] + preamble
        cx = cy = 0.0
        modal_feed = 3000.0
        for ln in preamble:
            gm = G_MOVE_RE.match(ln.split(";", 1)[0].strip())
            if gm:
                t = _parse_g_tokens(gm.group(2))
                cx, cy = t.get("X", cx), t.get("Y", cy)
                if t.get("F", 0.0) > 0:
                    modal_feed = t["F"]

        for idx, lyr in enumerate(layers):
            l_lines = lyr["lines"]
            l_z = lyr["z"]
            l_lh = lyr["lh"] or layer_height
            next_tree = trees[idx + 1] if idx + 1 < len(trees) else None
            next_arr = arrs[idx + 1] if idx + 1 < len(arrs) else None
            c_xy = centroids[idx]
            if idx < 1 or l_z is None or next_tree is None or next_arr is None or c_xy is None:
                for ln in l_lines:
                    gm = G_MOVE_RE.match(ln.split(";", 1)[0].strip())
                    if gm:
                        t = _parse_g_tokens(gm.group(2))
                        cx, cy = t.get("X", cx), t.get("Y", cy)
                        if t.get("F", 0.0) > 0:
                            modal_feed = t["F"]
                out_lines.extend(l_lines)
                continue

            min_step = l_lh / max(slope_tan, 0.1)
            max_step = max(min_step * 4.0, l_lh * 8.0)
            max_dz = round(l_lh * max_ratio, 3)

            in_outer = False
            z_dirty = False
            layer_moves = 0
            new_l: list[str] = []

            for ln in l_lines:
                st = ln.strip()
                if st.startswith(";"):
                    low = st.lower()
                    if low.startswith("; feature:"):
                        if z_dirty:
                            new_l.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "ZAA restore Z"))
                            z_dirty = False
                        in_outer = "outer wall" in low
                    new_l.append(ln)
                    continue

                code = st.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if not gm:
                    new_l.append(ln)
                    continue

                toks = _parse_g_tokens(gm.group(2))
                nx = toks.get("X", cx)
                ny = toks.get("Y", cy)
                ne = toks.get("E", 0.0)
                nf = toks.get("F")
                if nf is not None and nf > 0:
                    modal_feed = nf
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
                        d_next, nn_idx = next_tree.query([px, py])
                        # SIGN CHECK: nearest point on next layer must be CLOSER to centroid than (px, py)
                        # (inward-receding top slope). Outward overhangs have r_next > r_curr -> skipped!
                        r_curr = math.hypot(px - c_xy[0], py - c_xy[1])
                        qx, qy = float(next_arr[nn_idx, 0]), float(next_arr[nn_idx, 1])
                        r_next = math.hypot(qx - c_xy[0], qy - c_xy[1])
                        is_inward_receding = (r_curr - r_next) > 0.05

                        if is_inward_receding and min_step <= d_next <= max_step:
                            # Smooth cosine taper at both ends (zero cliff jumps!)
                            frac = (d_next - min_step) / max(max_step - min_step, 1e-3)
                            weight = math.sin(math.pi * min(1.0, max(0.0, frac)))
                            dz = round(max_dz * max(0.15, weight), 3)
                            emitted_mod = True
                        else:
                            dz = 0.0
                        pz = max(l_lh, l_z + dz)
                        # Cap E boost to <= 1.20x to avoid cumulative over-extrusion on uniform slopes
                        e_seg = (ne / n_seg) * min(1.20, 1.0 + 0.5 * (dz / max(l_lh, 0.05)))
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
                    new_l.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "ZAA restore Z"))
                    z_dirty = False

                cx, cy = nx, ny
                new_l.append(ln)

            if z_dirty:
                new_l.extend(_emit_z_move_preserve_feed(l_z, modal_feed, "ZAA restore Z"))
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
        "arcs_linearized": tot_arcs,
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
    retract_mm: float = 0.80,
) -> dict:
    """
    Appends a collision-checked, low-flow non-planar ironing pass strictly BEFORE
    '; MACHINE_END_GCODE_START' (while nozzle is hot and filament loaded), using full-segment
    obstacle rasterization (excluding supports/wipe towers), KD-tree shroud clearance checks,
    and proper deretraction/retraction between passes.
    """
    import numpy as np
    from scipy.spatial import cKDTree

    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_npiron{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    max_slope_tan = math.tan(math.radians(max(3.0, min(28.0, float(max_slope_deg)))))
    processed = []
    tot_passes = tot_points = tot_arcs = 0

    for member, raw_lines in plates:
        _assert_relative_extrusion(raw_lines, "non-planar-ironing")
        lines, arcs_lin = _linearize_extruding_arcs(raw_lines, chord_mm=0.5)
        tot_arcs += arcs_lin
        preamble, layers = _split_lines_by_layer(lines)
        if not layers:
            processed.append((member, lines))
            continue

        # Rasterize ALL part segments (excluding Support / Wipe tower / Brim / Skirt) into Z(x, y)
        step = max(0.25, float(grid_step_mm))
        z_map: dict[tuple[int, int], float] = {}
        top_z_map: dict[tuple[int, int], float] = {}
        cx = cy = 0.0
        for lyr in layers:
            lz = lyr["z"]
            if lz is None:
                continue
            in_top = False
            is_non_part = False
            for ln in lyr["lines"]:
                st = ln.strip()
                if st.startswith(";"):
                    low = st.lower()
                    if low.startswith("; feature:"):
                        in_top = "top surface" in low
                        is_non_part = any(k in low for k in ("support", "wipe tower", "brim", "skirt", "prime"))
                    continue
                code = st.split(";", 1)[0].strip()
                gm = G_MOVE_RE.match(code)
                if not gm:
                    continue
                toks = _parse_g_tokens(gm.group(2))
                nx = toks.get("X", cx)
                ny = toks.get("Y", cy)
                if gm.group(1) == "1" and toks.get("E", 0.0) > 0.0 and ("X" in toks or "Y" in toks) and not is_non_part:
                    dist = math.hypot(nx - cx, ny - cy)
                    n_seg = max(1, int(math.ceil(dist / step)))
                    for k in range(n_seg + 1):
                        t = k / n_seg
                        px = cx + (nx - cx) * t
                        py = cy + (ny - cy) * t
                        key = (int(round(px / step)), int(round(py / step)))
                        if key not in z_map or lz > z_map[key]:
                            z_map[key] = lz
                        if in_top and (key not in top_z_map or lz > top_z_map[key]):
                            top_z_map[key] = lz
                cx, cy = nx, ny

        if len(z_map) < 4 or not top_z_map:
            processed.append((member, lines))
            continue

        all_keys = list(z_map.keys())
        all_coords = np.asarray([[k[0] * step, k[1] * step] for k in all_keys], dtype=np.float64)
        all_zvals = np.asarray([z_map[k] for k in all_keys], dtype=np.float64)
        obs_tree = cKDTree(all_coords)

        safe_rows: dict[int, list[tuple[float, float, float]]] = {}
        for gx, gy in sorted(top_z_map.keys()):
            z0 = top_z_map[(gx, gy)]
            # Only iron truly exposed top cells (nothing printed above them)
            if z_map.get((gx, gy), z0) > z0 + 0.05:
                continue
            z_l = z_map.get((gx - 1, gy), z0)
            z_r = z_map.get((gx + 1, gy), z0)
            z_d = z_map.get((gx, gy - 1), z0)
            z_u = z_map.get((gx, gy + 1), z0)
            grad = math.hypot((z_r - z_l) / (2.0 * step), (z_u - z_d) / (2.0 * step))
            if grad > max_slope_tan:
                continue
            x0, y0 = gx * step, gy * step
            near_idx = obs_tree.query_ball_point([x0, y0], float(nozzle_clearance_mm))
            if near_idx:
                pts_near = all_coords[near_idx]
                dists = np.hypot(pts_near[:, 0] - x0, pts_near[:, 1] - y0)
                mask = dists > 1e-6
                if np.any(mask):
                    dz_above = all_zvals[near_idx][mask] - z0
                    if np.any(dz_above > dists[mask] * max_slope_tan + 0.15):
                        continue
            row_idx = int(round(y0 / max(spacing_mm, 0.15)))
            safe_rows.setdefault(row_idx, []).append((x0, y0, z0))

        iron_lines: list[str] = []
        max_z = float(np.max(all_zvals))
        feed = int(round(max(5.0, float(ironing_speed_mm_s)) * 60.0))
        # Accurate thin-film volumetric E: spacing * 0.05 mm film * flow / 2.4053 mm^2 (1.75 mm filament)
        e_per_mm = (max(0.10, float(spacing_mm)) * 0.05 * max(0.02, min(0.25, float(flow_ratio)))) / 2.4053
        retract = max(0.0, min(2.0, float(retract_mm)))

        sorted_rows = sorted(safe_rows.keys())
        for r_i, rk in enumerate(sorted_rows):
            pts = sorted(safe_rows[rk], key=lambda p: p[0], reverse=(r_i % 2 == 1))
            if len(pts) < 2:
                continue
            x_s, y_s, z_s = pts[0]
            iron_lines.append(f"G0 Z{min(250.0, max(max_z + 1.5, z_s + 1.5)):.3f} F6000")
            iron_lines.append(f"G0 X{x_s:.3f} Y{y_s:.3f} F9000")
            iron_lines.append(f"G1 Z{z_s:.3f} F1200")
            if retract > 0:
                iron_lines.append(f"G1 E{retract:.3f} F2100 ; deretract for ironing pass")
            px, py = x_s, y_s
            for nx, ny, nz in pts[1:]:
                seg_d = math.hypot(nx - px, ny - py)
                if seg_d > step * 2.5:
                    if retract > 0:
                        iron_lines.append(f"G1 E-{retract:.3f} F2100 ; retract across ironing gap")
                    iron_lines.append(f"G0 Z{min(250.0, max(max_z + 1.5, nz + 1.5)):.3f} F6000")
                    iron_lines.append(f"G0 X{nx:.3f} Y{ny:.3f} F9000")
                    iron_lines.append(f"G1 Z{nz:.3f} F1200")
                    if retract > 0:
                        iron_lines.append(f"G1 E{retract:.3f} F2100 ; deretract")
                else:
                    iron_lines.append(f"G1 X{nx:.3f} Y{ny:.3f} Z{nz:.3f} E{seg_d * e_per_mm:.5f} F{feed}")
                    tot_points += 1
                px, py = nx, ny
            if retract > 0:
                iron_lines.append(f"G1 E-{retract:.3f} F2100 ; retract after ironing row")
            tot_passes += 1

        if not iron_lines:
            processed.append((member, lines))
            continue

        body = list(preamble)
        for lyr in layers:
            body.extend(lyr["lines"])

        # CRITICAL FIX: Anchor strictly BEFORE '; MACHINE_END_GCODE_START' (never after M104 S0 / filament unload!)
        insert_idx = None
        for marker in ("; machine_end_gcode_start", "; filament_end_gcode", "; end gcode", "; executable_block_end"):
            for bi in range(len(body) - 1, -1, -1):
                if marker in body[bi].strip().lower():
                    insert_idx = bi
                    break
            if insert_idx is not None:
                break
        if insert_idx is None:
            insert_idx = len(body)

        iron_block = [
            f"; NON_PLANAR_IRONING_APPLIED passes={tot_passes} max_slope_deg={max_slope_deg} spacing={spacing_mm} flow={flow_ratio}",
            "; FEATURE: Ironing",
            *iron_lines,
            f"G0 Z{min(250.0, max_z + 2.0):.3f} F6000 ; safe lift after non-planar ironing",
        ]
        out_lines = body[:insert_idx] + iron_block + body[insert_idx:]
        processed.append((member, out_lines))

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "non-planar-ironing",
        "input": str(src),
        "output": str(dst),
        "ironing_passes": tot_passes,
        "ironing_points": tot_points,
        "arcs_linearized": tot_arcs,
        "max_slope_deg": max_slope_deg,
        "nozzle_clearance_mm": nozzle_clearance_mm,
    }


def create_layer_rescue(
    input_path: str,
    output_path: str = None,
    resume_z_mm: float = 5.0,
    safe_z_lift_mm: float = 5.0,
    plate_index: int = 1,
) -> dict:
    """
    Creates a hardware-safe print-recovery G-code / .gcode.3mf starting from resume_z_mm.
    - Homes ONLY X and Y (G28 X Y); NEVER homes Z (no bare G28/G29).
    - Preserves G29.2 S1 (ABL mesh), G29.1 Z-trim, M975 S1, M412 S1, M106 P2 S0.
    - Primes OUTSIDE the 18x28 mm cutter exclusion zone (X40 Y5) and moves XY over the part
      BEFORE descending to actual_z (never drags nozzle horizontally at print height!).
    - Never emits unclosed M620 S<n>A AMS stall commands.
    """
    if resume_z_mm <= 0.0:
        raise ValueError(f"resume_z_mm must be > 0, got {resume_z_mm}")

    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_rescue_z{resume_z_mm:.2f}{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    p_idx = max(0, min(len(plates) - 1, int(plate_index) - 1))
    member, lines = plates[p_idx]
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
    aux_fan = "M106 P2 S0"
    exhaust_fan = "M106 P3 S102"
    z_trim_line = None

    # Scan preamble for Z-trim/bed/M900, and layers[:target_idx] for active print nozzle temp & fans
    for ln in preamble:
        code = ln.split(";", 1)[0].strip()
        if not code:
            continue
        if re.match(r"^G29\.1\s+Z", code, re.IGNORECASE):
            z_trim_line = code
        mb = re.match(r"^M1[49]0\s+[SR]([0-9]*\.?[0-9]+)", code, re.IGNORECASE)
        if mb and float(mb.group(1)) > 25:
            bed_temp = int(round(float(mb.group(1))))
        if re.match(r"^M900\s+(?:T\d+\s+)?K", code, re.IGNORECASE):
            m900_line = code
        mn = re.match(r"^M10[49]\s+(?:T\d+\s+)?[SR]([0-9]*\.?[0-9]+)", code, re.IGNORECASE)
        if mn and 170 <= float(mn.group(1)) <= 245:
            nozzle_temp = int(round(float(mn.group(1))))

    for lyr in layers[:target_idx]:
        for ln in lyr["lines"]:
            code = ln.split(";", 1)[0].strip()
            if not code:
                continue
            mn = re.match(r"^M10[49]\s+(?:T\d+\s+)?[SR]([0-9]*\.?[0-9]+)", code, re.IGNORECASE)
            if mn and float(mn.group(1)) >= 170:
                nozzle_temp = int(round(float(mn.group(1))))
            mb = re.match(r"^M1[49]0\s+[SR]([0-9]*\.?[0-9]+)", code, re.IGNORECASE)
            if mb and float(mb.group(1)) > 25:
                bed_temp = int(round(float(mb.group(1))))
            if re.match(r"^M900\s+(?:T\d+\s+)?K", code, re.IGNORECASE):
                m900_line = code
            if re.match(r"^M106\s+(?:P1\s+)?S\d+", code, re.IGNORECASE):
                part_fan = code
            if re.match(r"^M106\s+P2\s+S\d+", code, re.IGNORECASE):
                aux_fan = code
            if re.match(r"^M106\s+P3\s+S\d+", code, re.IGNORECASE):
                exhaust_fan = code

    # Find first XY coordinate in resume layer so we travel at park_z BEFORE descending to actual_z
    first_x = first_y = None
    for ln in layers[target_idx]["lines"]:
        gm = G_MOVE_RE.match(ln.split(";", 1)[0].strip())
        if gm:
            toks = _parse_g_tokens(gm.group(2))
            if "X" in toks and "Y" in toks:
                first_x, first_y = toks["X"], toks["Y"]
                break

    park_z = min(250.0, round(actual_z + max(2.0, float(safe_z_lift_mm)), 3))
    rescue_header = [
        "; ================================================================",
        f"; BAMBU P1S LAYER RESCUE -- Resume from Z={actual_z:.3f} mm (Layer {target_idx + 1})",
        "; OPERATOR PRE-CHECK: Part MUST remain firmly attached to PEI bed and filament loaded.",
        f"; Position nozzle safely >= {park_z:.2f} mm above bed before starting!",
        "; Safety: Uses XY-only homing (G28 X Y). Z-homing & bed-leveling skipped.",
        "; ================================================================",
        "G90 ; absolute positioning",
        "M83 ; relative extrusion",
        "G29.2 S1 ; re-enable stored ABL bed mesh",
        "M975 S1 ; keep input shaping / vibration suppression",
        "M412 S1 ; keep filament runout detection",
        f"M140 S{bed_temp} ; start heating bed",
        f"M104 S{nozzle_temp} ; start heating nozzle",
        f"M190 S{bed_temp} ; wait for bed",
        f"M109 S{nozzle_temp} ; wait for nozzle",
        "G28 X Y ; home XY ONLY -- NEVER home Z into printed part!",
        f"G92 Z{park_z:.3f} ; set logical Z to safe parked height {park_z:.3f} mm",
        "G1 X40.0 Y5.0 F6000 ; move outside 18x28 mm cutter exclusion zone for prime",
        "G1 E2.0 F300 ; small nozzle prime",
        "G92 E0",
        aux_fan,
        part_fan,
        exhaust_fan,
    ]
    if z_trim_line:
        rescue_header.insert(9, z_trim_line)
    if m900_line:
        rescue_header.append(m900_line)
    if first_x is not None and first_y is not None:
        rescue_header.append(f"G0 X{first_x:.3f} Y{first_y:.3f} F9000 ; travel over resume point at safe Z BEFORE lowering")
    rescue_header.append(f"G1 Z{actual_z:.3f} F1200 ; descend vertically to resume layer Z")

    rescued_lines = rescue_header
    for lyr in layers[target_idx:]:
        rescued_lines.extend(lyr["lines"])

    out_plates = list(plates)
    out_plates[p_idx] = (member, rescued_lines)
    _write_gcode_output(src, dst, is_3mf, out_plates)
    return {
        "operation": "layer-rescue",
        "input": str(src),
        "output": str(dst),
        "plate_index": p_idx + 1,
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
    plate_index: int | None = None,
) -> dict:
    """Inserts M400 U1 AFTER layer-change retraction at the first layer with Z >= pause_z_mm."""
    if pause_z_mm <= 0.0:
        raise ValueError(f"pause_z_mm must be > 0, got {pause_z_mm}")
    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_pause{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    target_indices = [max(0, min(len(plates) - 1, plate_index - 1))] if plate_index is not None else list(range(len(plates)))
    out_plates = list(plates)
    injected_z = None

    for pi in target_indices:
        member, lines = plates[pi]
        preamble, layers = _split_lines_by_layer(lines)
        plate_injected = None
        out_lines = list(preamble)
        for lyr in layers:
            l_lines = list(lyr["lines"])
            if plate_injected is None and lyr["z"] is not None and lyr["z"] >= pause_z_mm - 0.02:
                insert_at = 1
                for j, ln in enumerate(l_lines[:12]):
                    low = ln.strip().lower()
                    if low.startswith("; z_height:"):
                        insert_at = j + 1
                    else:
                        gm = G_MOVE_RE.match(ln.split(";", 1)[0].strip())
                        if gm and _parse_g_tokens(gm.group(2)).get("E", 0.0) < 0.0:
                            insert_at = j + 1
                            break
                l_lines.insert(insert_at, f"M400 U1 ; {comment} (Z={lyr['z']:.3f}mm)")
                plate_injected = lyr["z"]
                if injected_z is None:
                    injected_z = plate_injected
            out_lines.extend(l_lines)
        out_plates[pi] = (member, out_lines)

    if injected_z is None:
        raise ValueError(f"No layer found with Z >= {pause_z_mm:.2f} mm for pause injection.")

    _write_gcode_output(src, dst, is_3mf, out_plates)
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
    """
    Applies deterministic perpendicular micro-texture to '; FEATURE: Outer wall' strictly inside
    layer Z_HEIGHT in [z_min .. z_max] (unaffected by Z-hop!), with arc linearization and exact
    arc-length E compensation so displaced zig-zags never under-extrude.
    """
    if z_min >= z_max:
        raise ValueError(f"z_min ({z_min}) must be strictly less than z_max ({z_max})")

    src = Path(input_path).resolve()
    if output_path is None:
        stem = src.stem.replace(".gcode", "")
        dst = src.with_name(f"{stem}_fuzzy{'.gcode.3mf' if src.suffix.lower() == '.3mf' else src.suffix}")
    else:
        dst = Path(output_path).resolve()

    is_3mf, plates = _load_gcode_source(src)
    processed = []
    tot_moves = 0
    tot_arcs = 0

    for member, raw_lines in plates:
        _assert_relative_extrusion(raw_lines, "fuzzy-band")
        lines, arcs_lin = _linearize_extruding_arcs(raw_lines, chord_mm=0.5)
        tot_arcs += arcs_lin

        curr_x = curr_y = 0.0
        layer_z = 0.0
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
                        layer_z = float(st.split(":", 1)[1].strip())
                    except ValueError:
                        pass
                elif low.startswith("; feature:"):
                    in_outer_wall = "outer wall" in low
                out_lines.append(ln)
                continue

            code = st.split(";", 1)[0].strip()
            gm = G_MOVE_RE.match(code)
            if not gm:
                out_lines.append(ln)
                continue

            toks = _parse_g_tokens(gm.group(2))
            nx = toks.get("X", curr_x)
            ny = toks.get("Y", curr_y)
            ne = toks.get("E", 0.0)
            nf = toks.get("F")

            if (
                in_outer_wall
                and gm.group(1) == "1"
                and z_min <= layer_z <= z_max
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
                    e_per_mm = ne / dist
                    prev_x, prev_y = curr_x, curr_y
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
                        actual_len = math.hypot(px - prev_x, py - prev_y)
                        out_lines.append(
                            f"G1 X{px:.3f} Y{py:.3f} E{actual_len * e_per_mm:.5f}{f_str if si == 1 else ''}"
                        )
                        prev_x, prev_y = px, py
                    moves_fuzzified += 1
                    curr_x, curr_y = nx, ny
                    continue

            curr_x, curr_y = nx, ny
            out_lines.append(ln)

        tot_moves += moves_fuzzified
        processed.append((member, out_lines))

    _write_gcode_output(src, dst, is_3mf, processed)
    return {
        "operation": "fuzzy-band",
        "input": str(src),
        "output": str(dst),
        "z_range": [z_min, z_max],
        "amplitude_mm": amplitude_mm,
        "moves_fuzzified": tot_moves,
        "arcs_linearized": tot_arcs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Arc-Safe G-Code & .gcode.3mf Post-Processing Engine (Bambu Lab P1S)")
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
    p_brick.add_argument("--sine-amp-ratio", type=float, default=0.22)

    p_zaa = sub.add_parser("zaa", help="Apply sign-checked Z Anti-Aliasing (ZAA) to inward-receding shallow sloped outer walls")
    p_zaa.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_zaa.add_argument("--out", default=None)
    p_zaa.add_argument("--layer-height", type=float, default=0.20)
    p_zaa.add_argument("--max-slope", type=float, default=38.0)
    p_zaa.add_argument("--max-offset-ratio", type=float, default=0.25)
    p_zaa.add_argument("--segment-mm", type=float, default=1.5)

    p_npi = sub.add_parser("non-planar-ironing", help="Append collision-checked non-planar contour ironing before MACHINE_END_GCODE")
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
    p_rescue.add_argument("--plate", type=int, default=1)

    p_pause = sub.add_parser("inject-pause", help="Insert M400 U1 pause at target Z")
    p_pause.add_argument("input", help="Input .gcode or .gcode.3mf")
    p_pause.add_argument("--out", default=None)
    p_pause.add_argument("--z", type=float, required=True)
    p_pause.add_argument("--comment", default="Pause for embedded hardware")
    p_pause.add_argument("--plate", type=int, default=None)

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
            args.input, args.out, args.layer_height, args.shift_ratio, args.mult, args.start_layer,
            sine_infill=args.sine_infill, sine_wavelength_mm=args.sine_wavelength, sine_amp_ratio=args.sine_amp_ratio,
        )
    elif args.cmd == "zaa":
        res = apply_z_anti_aliasing(
            args.input, args.out, args.layer_height, args.max_slope, args.max_offset_ratio, args.segment_mm,
        )
    elif args.cmd == "non-planar-ironing":
        res = apply_non_planar_ironing(
            args.input, args.out, args.max_slope, args.spacing, args.speed, args.flow, args.clearance,
        )
    elif args.cmd == "layer-rescue":
        res = create_layer_rescue(args.input, args.out, args.resume_z, args.safe_lift, plate_index=args.plate)
    elif args.cmd == "inject-pause":
        res = inject_pause_gcode(args.input, args.out, args.z, args.comment, plate_index=args.plate)
    elif args.cmd == "fuzzy-band":
        res = apply_fuzzy_band(args.input, args.out, args.z_min, args.z_max, args.amp, args.dist)
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
