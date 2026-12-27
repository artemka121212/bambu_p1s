"""
Assembly, Joinery, Oversize Auto-Splitter, Fit-Check Coupon & Stability Core
----------------------------------------------------------------------------
Reusable multi-part engineering toolkit for Bambu Lab P1S:
1. Hidden butterfly dovetail keys & exact-neck blind sockets (calibrated 0.08 mm PETG-HF fit).
2. Puzzle-dovetail tabs & true 45-deg helical FDM trapezoidal / bd_warehouse threads (with solid core!).
3. Multi-cell Gridfinity bins (42 mm pitch, 3.75 mm standard baseplate foot fillets, safe outer chamfers).
4. Analytic openGrid modular tiles & locking snaps (explicitly positioned lofts, side-flat hooks).
5. Oversized part auto-splitter (> 256 mm P1S bed) + 5-min Fit-Check Coupons + cutter-aware plate nesting.
6. 3D Assembly Collision (exact B-rep + manifold3d fallback), seeded cKDTree clearance, & CoG Tipping Audit.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import ConvexHull, cKDTree
import trimesh
from build123d import (
    Align,
    Axis,
    Box,
    BuildPart,
    Cone,
    Cylinder,
    Face,
    Helix,
    Location,
    Locations,
    Part,
    Plane,
    Pos,
    Rotation,
    Vector,
    Wire,
    chamfer,
    extrude,
    loft,
    sweep,
)

from cad_core import align_part_to_bed, export_cad_part
from dfm_validator import BAMBU_MAX_Z


def make_butterfly_polygon_pts(half_len: float, half_neck: float, half_head: float) -> list[tuple[float, float]]:
    """2D symmetric bow-tie / double-dovetail profile centered at (0, 0), axis along X."""
    return [
        (-half_len, -half_head),
        (0.0, -half_neck),
        (+half_len, -half_head),
        (+half_len, +half_head),
        (0.0, +half_neck),
        (-half_len, +half_head),
    ]


def make_hidden_butterfly_key(
    half_len: float = 15.0,
    neck_w: float = 8.4,
    head_w: float = 14.4,
    thickness: float = 4.8,
    xy_clearance: float = 0.08,
    z_clearance: float = 0.25,
    mark_dots: int = 0,
) -> Part:
    """
    Double-ended hidden dovetail ('butterfly') key calibrated for Bambu P1S (0.08 mm snug PETG-HF).
    Includes self-wedging vertical lead-in taper, 45-deg bed/top chamfers, and central pry slot.
    """
    h = float(thickness) - float(z_clearance)
    if h < 1.8:
        raise ValueError(f"Effective butterfly key height ({h:.2f} mm) too thin; require thickness - z_clearance >= 1.8 mm.")

    hl = half_len - xy_clearance
    hn = (neck_w * 0.5) - xy_clearance
    hh = (head_w * 0.5) - xy_clearance
    lead_taper = 0.06
    cham_h = min(0.45, h * 0.20)

    pts_lock = make_butterfly_polygon_pts(hl, hn, hh)
    pts_lead = make_butterfly_polygon_pts(hl - lead_taper, hn - lead_taper, hh - lead_taper)
    pts_bot = make_butterfly_polygon_pts(hl - lead_taper - cham_h, hn - lead_taper - cham_h, hh - lead_taper - cham_h)
    pts_top = make_butterfly_polygon_pts(hl - cham_h, hn - cham_h, hh - cham_h)

    z_lock0 = min(h - cham_h - 0.15, max(cham_h + 0.15, 0.40 * h))
    w_bot = Wire.make_polygon([Vector(x, y, 0.0) for x, y in pts_bot])
    w_m1 = Wire.make_polygon([Vector(x, y, cham_h) for x, y in pts_lead])
    w_m2 = Wire.make_polygon([Vector(x, y, z_lock0) for x, y in pts_lock])
    w_m3 = Wire.make_polygon([Vector(x, y, h - cham_h) for x, y in pts_lock])
    w_top = Wire.make_polygon([Vector(x, y, h) for x, y in pts_top])

    body = loft([Face(w_bot), Face(w_m1), Face(w_m2), Face(w_m3), Face(w_top)], ruled=True)

    pry_w = min(3.2, max(2.0, half_len * 0.22))
    pry_len = max(1.8, neck_w - 2.6)
    pry_depth = min(1.8, h * 0.55)
    pry = Pos(0, 0, h - pry_depth + 0.1) * Box(
        pry_w, pry_len, pry_depth + 0.3, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    if mark_dots > 0:
        dx_m = half_len * 0.5
        dot_xs = [-dx_m] if mark_dots == 1 else [-dx_m, +dx_m]
        for dx in dot_xs:
            pry = pry + Pos(dx, 0.0, h - 0.55) * Cylinder(
                radius=0.95, height=0.8, align=(Align.CENTER, Align.CENTER, Align.MIN)
            )
    return body - pry


def make_butterfly_socket_cutter(
    side: str = "L",
    half_len: float = 15.0,
    neck_w: float = 8.4,
    head_w: float = 14.4,
    depth: float = 5.0,
) -> Part:
    """
    Creates a recessed blind half-butterfly socket cutter along X=0 seam edge.
    Uses exact linear extrapolation (hn - ext * slope) past X=0 so neck width at X=0 is EXACTLY neck_w!
    """
    hn = float(neck_w) * 0.5
    hh = float(head_w) * 0.5
    slope = (hh - hn) / max(float(half_len), 1e-6)
    ext = 0.4
    # Moving past X=0 along the angled sidewall narrows width linearly: y(x=+-ext) = hn - ext * slope
    y_ext = max(0.5, hn - ext * slope)
    if side.upper() == "L":
        pts = [
            (-half_len, -hh),
            (+ext, -y_ext),
            (+ext, +y_ext),
            (-half_len, +hh),
        ]
    else:
        pts = [
            (-ext, -y_ext),
            (+half_len, -hh),
            (+half_len, +hh),
            (-ext, +y_ext),
        ]
    face = Face(Wire.make_polygon([Vector(x, y, 0.0) for x, y in pts]))
    # Extrude slightly below Z=0 (-0.1) so subtraction from a Z=0 base is non-coplanar and exact depth
    return Pos(0, 0, -0.1) * extrude(face, amount=float(depth) + 0.1)


def make_puzzle_dovetail_tab_pts(
    half_len: float = 6.5,
    neck_w: float = 7.6,
    head_w: float = 12.4,
    clearance: float = 0.0,
    back_overlap: float = 0.25,
) -> list[tuple[float, float]]:
    """2D XY polygon of a single-sided puzzle-dovetail tab protruding along +X."""
    hn = (neck_w * 0.5) + clearance
    hh = (head_w * 0.5) + clearance
    tip_x = half_len + (clearance * 1.8 if clearance > 0 else 0.0)
    return [
        (-back_overlap, -hn),
        (tip_x, -hh),
        (tip_x, +hh),
        (-back_overlap, +hn),
    ]


def make_fdm_45_helical_thread(
    major_d: float,
    pitch: float,
    length: float,
    internal_cutter: bool = False,
    radial_clearance: float = 0.30,
) -> Part:
    """
    Builds a true 360-deg axisymmetric ~45-deg flank helical FDM trapezoidal thread rod or
    female cutter oriented along +Z from Z=0..length (guaranteed <=48 deg flank even on fine pitches!).
    """
    eff_major_r = (major_d * 0.5) + (radial_clearance if internal_cutter else 0.0)
    tan_a = math.tan(math.radians(44.5))
    # Scale crest width with pitch so M3..M16 fine pitches preserve true ~45-deg flanks instead of flattening to 87 deg!
    crest_w = min(max(0.32, round(pitch * 0.24, 4)), pitch * 0.30)
    crest_half = crest_w * 0.5
    max_flank_dz = max(0.08, (pitch * 0.44) - crest_half)
    thread_depth = min(round(pitch * 0.2875, 4), round(max_flank_dz * tan_a, 4))
    eff_minor_r = max(0.4, eff_major_r - thread_depth)

    flank_dz = thread_depth / tan_a
    dz_minor = crest_half + flank_dz
    max_embed = max(0.02, ((pitch * 0.48) - dz_minor) * tan_a)
    r_embed = min(0.25, max(0.06, max_embed))
    dz_inner = dz_minor + r_embed / tan_a

    extra_bot = pitch * 1.0
    extra_top = pitch * 1.0
    helix = Helix(
        pitch=pitch,
        height=length + extra_bot + extra_top,
        radius=eff_minor_r,
        center=(0.0, 0.0, -extra_bot),
    )
    p0 = helix.position_at(0)
    t0 = helix.tangent_at(0)
    cos_a = float(t0.Y)

    pl = Plane(origin=p0, x_dir=(1, 0, 0), z_dir=t0)
    pts2d = [
        (-r_embed, -dz_inner * cos_a),
        (thread_depth, -crest_half * cos_a),
        (thread_depth, +crest_half * cos_a),
        (-r_embed, +dz_inner * cos_a),
    ]
    prof_face = pl * Face(Wire.make_polygon([Vector(u, v, 0.0) for u, v in pts2d]))
    coil = sweep(prof_face, path=helix, is_frenet=True)

    core = Cylinder(radius=eff_minor_r, height=length, align=(Align.CENTER, Align.CENTER, Align.MIN))
    if internal_cutter:
        clip = Cylinder(radius=eff_major_r + 0.3, height=length, align=(Align.CENTER, Align.CENTER, Align.MIN))
        threaded = core + (coil & clip)
        lead_h = min(1.8, length * 0.16)
        bot_lead = Cone(bottom_radius=eff_major_r + 0.35, top_radius=eff_minor_r, height=lead_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        top_lead = Pos(0, 0, length - lead_h) * Cone(bottom_radius=eff_minor_r, top_radius=eff_major_r + 0.35, height=lead_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        return threaded + bot_lead + top_lead

    cham = min(1.6, length * (0.14 if length < 5.0 else 0.16))
    mid_h = max(0.2, length - 2.0 * cham)
    r_tap = max(0.3, eff_minor_r - 0.05)
    env = (
        Cone(bottom_radius=r_tap, top_radius=eff_major_r + 0.05, height=cham, align=(Align.CENTER, Align.CENTER, Align.MIN))
        + Pos(0, 0, cham) * Cylinder(radius=eff_major_r + 0.05, height=mid_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        + Pos(0, 0, cham + mid_h) * Cone(bottom_radius=eff_major_r + 0.05, top_radius=r_tap, height=cham, align=(Align.CENTER, Align.CENTER, Align.MIN))
    )
    return core + (coil & env)


def make_standard_thread(
    major_diameter: float,
    pitch: float,
    length: float,
    external: bool = True,
    interference: float = 0.25,
) -> Part:
    """
    Wrapper around bd_warehouse.thread.IsoThread for standard metric threads.
    Fuses a solid minor-diameter core for BOTH external screws AND internal hole cutters
    (preventing un-drilled solid plugs inside female threads!).
    """
    try:
        from bd_warehouse.thread import IsoThread

        th = IsoThread(
            major_diameter=major_diameter,
            pitch=pitch,
            length=length,
            external=external,
            end_finishes=("square", "square"),
            interference=interference,
        )
        # Fuse solid core for both external rod AND internal hole cutter
        r_core = max(0.4, (major_diameter * 0.5) - (pitch * 0.54) + (0.0 if external else interference * 0.5))
        core = Cylinder(radius=r_core, height=length, align=(Align.CENTER, Align.CENTER, Align.MIN))
        return align_part_to_bed(core + th)
    except Exception:
        return align_part_to_bed(
            make_fdm_45_helical_thread(
                major_d=major_diameter,
                pitch=pitch,
                length=length,
                internal_cutter=not external,
                radial_clearance=interference,
            )
        )


def _rect_wire(sx: float, sy: float, z: float = 0.0) -> Wire:
    hx, hy = sx * 0.5, sy * 0.5
    return Wire.make_polygon([Vector(-hx, -hy, z), Vector(+hx, -hy, z), Vector(+hx, +hy, z), Vector(-hx, +hy, z)])


def _rounded_rect_wire(sx: float, sy: float, radius: float, z: float = 0.0, arc_steps: int = 4) -> Wire:
    """Builds a closed rounded-rectangle Wire at Z for standard Gridfinity 3.75 mm foot corners."""
    hx, hy = sx * 0.5, sy * 0.5
    r = min(float(radius), hx - 0.1, hy - 0.1)
    if r <= 0.05:
        return _rect_wire(sx, sy, z)
    pts: list[Vector] = []
    corners = [
        (hx - r, hy - r, 0.0, math.pi * 0.5),
        (-hx + r, hy - r, math.pi * 0.5, math.pi),
        (-hx + r, -hy + r, math.pi, math.pi * 1.5),
        (hx - r, -hy + r, math.pi * 1.5, math.pi * 2.0),
    ]
    for cx, cy, a0, a1 in corners:
        for k in range(arc_steps + 1):
            a = a0 + (a1 - a0) * (k / arc_steps)
            pts.append(Vector(cx + r * math.cos(a), cy + r * math.sin(a), z))
    return Wire.make_polygon(pts)


def make_gridfinity_bin(
    grid_x: int = 1,
    grid_y: int = 1,
    height_u: int = 4,
    wall_mm: float = 1.68,
    magnet_holes: bool = True,
    magnet_diam_mm: float = 6.18,
    magnet_depth_mm: float = 2.24,
) -> Part:
    """
    Analytic build123d Gridfinity bin (42.0 mm pitch, 0.5 mm clearance -> 41.5 mm nominal,
    7.0 mm Z-unit, standard 3.75 mm rounded baseplate feet, works cleanly for 1x1 AND multi-cell MxN,
    with uniform rounded inner cavity so wall thickness never thins at corners).
    """
    pitch = 42.0
    tol = 0.5
    outer_w = grid_x * pitch - tol
    outer_d = grid_y * pitch - tol
    foot_h = 4.75
    body_h = max(14.0, height_u * 7.0)
    floor_t = 2.4
    corner_r = 3.75

    # Build rounded stepped 42x42 Gridfinity feet (compatible with standard Gridfinity baseplates)
    outer_solid = None
    for ix in range(grid_x):
        for iy in range(grid_y):
            cx = (ix - (grid_x - 1) * 0.5) * pitch
            cy = (iy - (grid_y - 1) * 0.5) * pitch
            fw = pitch - tol
            w0 = _rounded_rect_wire(fw - 4.4, fw - 4.4, max(0.8, corner_r - 2.2), 0.0)
            w1 = _rounded_rect_wire(fw - 2.8, fw - 2.8, max(1.2, corner_r - 1.4), 0.8)
            w2 = _rounded_rect_wire(fw - 2.8, fw - 2.8, max(1.2, corner_r - 1.4), 2.6)
            w3 = _rounded_rect_wire(fw, fw, corner_r, foot_h)
            foot = Pos(cx, cy, 0.0) * loft([Face(w0), Face(w1), Face(w2), Face(w3)], ruled=True)
            outer_solid = foot if outer_solid is None else (outer_solid + foot)

    # Upper rounded body (avoids chamfer crash on internal multi-cell foot seams!)
    body_w_wire = _rounded_rect_wire(outer_w, outer_d, corner_r, foot_h)
    upper_body = extrude(Face(body_w_wire), amount=body_h - foot_h)
    outer_solid = outer_solid + upper_body

    # Keep-Out internal cavity with matching concentric inner radius (preserves exact wall_mm at corners!)
    inner_r = max(0.8, corner_r - float(wall_mm))
    cav_wire = _rounded_rect_wire(outer_w - 2.0 * wall_mm, outer_d - 2.0 * wall_mm, inner_r, foot_h + floor_t)
    cavity_solid = extrude(Face(cav_wire), amount=body_h)

    if magnet_holes:
        m_off = (pitch - tol) * 0.5 - 8.0
        for ix in range(grid_x):
            for iy in range(grid_y):
                cx = (ix - (grid_x - 1) * 0.5) * pitch
                cy = (iy - (grid_y - 1) * 0.5) * pitch
                for sx in (-m_off, m_off):
                    for sy in (-m_off, m_off):
                        mag = Pos(cx + sx, cy + sy, -0.1) * Cylinder(
                            radius=magnet_diam_mm * 0.5,
                            height=magnet_depth_mm + 0.1,
                            align=(Align.CENTER, Align.CENTER, Align.MIN),
                        )
                        cavity_solid = cavity_solid + mag

    return align_part_to_bed(outer_solid - cavity_solid)


def split_part_with_butterfly_joints(
    part: Part,
    axis: str = "X",
    cut_pos_mm: Optional[float] = None,
    key_positions: Optional[List[float]] = None,
    key_half_len: float = 14.0,
    key_thickness: float = 4.6,
    xy_clearance: float = 0.08,
) -> dict:
    """
    Splits an oversized Part (> 256 mm P1S bed) along axis ('X' or 'Y'), cuts matching
    blind butterfly dovetail sockets at Z=0 into both halves, and generates snug butterfly keys.
    """
    ax = axis.upper()
    bb = part.bounding_box()
    if bb.size.Z < key_thickness + 0.6:
        raise ValueError(
            f"Part Z thickness ({bb.size.Z:.2f} mm) is too thin for blind butterfly socket ({key_thickness:.2f} mm)."
        )
    if ax == "X":
        c_min, c_max = bb.min.X, bb.max.X
        span_perp_min, span_perp_max = bb.min.Y, bb.max.Y
    elif ax == "Y":
        c_min, c_max = bb.min.Y, bb.max.Y
        span_perp_min, span_perp_max = bb.min.X, bb.max.X
    else:
        raise ValueError("axis must be 'X' or 'Y'")

    cut = (c_min + c_max) * 0.5 if cut_pos_mm is None else float(cut_pos_mm)
    big = max(bb.size.X, bb.size.Y, bb.size.Z) + 40.0

    if ax == "X":
        box_a = Pos(cut - big * 0.5, (bb.min.Y + bb.max.Y) * 0.5, bb.min.Z - 10.0) * Box(
            big, big, big, align=(Align.CENTER, Align.CENTER, Align.MIN)
        )
        box_b = Pos(cut + big * 0.5, (bb.min.Y + bb.max.Y) * 0.5, bb.min.Z - 10.0) * Box(
            big, big, big, align=(Align.CENTER, Align.CENTER, Align.MIN)
        )
    else:
        box_a = Pos((bb.min.X + bb.max.X) * 0.5, cut - big * 0.5, bb.min.Z - 10.0) * Box(
            big, big, big, align=(Align.CENTER, Align.CENTER, Align.MIN)
        )
        box_b = Pos((bb.min.X + bb.max.X) * 0.5, cut + big * 0.5, bb.min.Z - 10.0) * Box(
            big, big, big, align=(Align.CENTER, Align.CENTER, Align.MIN)
        )

    half_a = part & box_a
    half_b = part & box_b

    if key_positions is None:
        mid_p = (span_perp_min + span_perp_max) * 0.5
        perp_span = span_perp_max - span_perp_min
        if perp_span > 55.0:
            key_positions = [span_perp_min + perp_span * 0.25, span_perp_max - perp_span * 0.25]
        else:
            key_positions = [mid_p]

    keys = []
    z_base = bb.min.Z
    for kp in key_positions:
        sock_a = make_butterfly_socket_cutter("L", half_len=key_half_len, depth=key_thickness)
        sock_b = make_butterfly_socket_cutter("R", half_len=key_half_len, depth=key_thickness)
        if ax == "X":
            loc = Location((cut, kp, z_base))
        else:
            loc = Location((kp, cut, z_base), (0, 0, 90))
        half_a = half_a - (loc * sock_a)
        half_b = half_b - (loc * sock_b)
        keys.append(
            align_part_to_bed(
                make_hidden_butterfly_key(
                    half_len=key_half_len,
                    thickness=key_thickness,
                    xy_clearance=xy_clearance,
                )
            )
        )

    return {
        "cut_pos_mm": round(cut, 3),
        "half_a": align_part_to_bed(half_a),
        "half_b": align_part_to_bed(half_b),
        "keys": keys,
    }


def create_fit_check_coupon(
    part: Part,
    model_name: str,
    target_dir: str,
    center_xy: Tuple[float, float] = (0.0, 0.0),
    window_xy_mm: Tuple[float, float] = (45.0, 45.0),
    z_start_mm: Optional[float] = None,
    thickness_mm: float = 2.4,
    nozzle_mm: float = 0.4,
) -> dict:
    """Slices a fast-printing (~5 min) local tolerance coupon and DFM-validates with exact nozzle_mm."""
    bb = part.bounding_box()
    z0 = bb.min.Z if z_start_mm is None else float(z_start_mm)
    wx, wy = float(window_xy_mm[0]), float(window_xy_mm[1])
    slab = Pos(center_xy[0], center_xy[1], z0) * Box(
        wx, wy, thickness_mm, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    coupon = part & slab
    return export_cad_part(coupon, f"{model_name}_fit_coupon", target_dir=target_dir, nozzle_mm=nozzle_mm)


def _part_to_trimesh(part: Part, tol: float = 0.025) -> trimesh.Trimesh:
    import tempfile
    from build123d import export_stl

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "part.stl"
        export_stl(part, str(tmp), tolerance=tol, angular_tolerance=0.12)
        return trimesh.load(str(tmp), force="mesh")


def verify_assembly(
    parts: Dict[str, Part],
    clearance_pairs: Optional[List[Tuple[str, str]]] = None,
    density_g_cm3: float = 1.28,
) -> dict:
    """
    Performs full 3D B-rep assembly audit across named parts in world coordinates:
    1. Pairwise B-rep intersection volume (with exact AABB overlap test and manifold3d fallback).
    2. Deterministic seeded cKDTree minimum surface air gap (6000 samples) for mating pairs.
    3. Combined 3D Center of Gravity & strict Z~0 ground footprint tipping margin (fails on degenerate hull).
    """
    names = list(parts.keys())
    mesh_cache: Dict[str, trimesh.Trimesh] = {}
    collisions = []
    warnings_list = []

    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            na, nb = names[i], names[j]
            pa, pb = parts[na], parts[nb]
            bba, bbb = pa.bounding_box(), pb.bounding_box()
            # Strict disjoint test: ONLY skip if separated by >= 1e-4 mm (catches thin 0.015 mm plate overlaps!)
            if (
                bba.max.X <= bbb.min.X - 1e-4 or bbb.max.X <= bba.min.X - 1e-4
                or bba.max.Y <= bbb.min.Y - 1e-4 or bbb.max.Y <= bba.min.Y - 1e-4
                or bba.max.Z <= bbb.min.Z - 1e-4 or bbb.max.Z <= bba.min.Z - 1e-4
            ):
                continue
            vol = 0.0
            try:
                inter = pa & pb
                vol = sum(float(s.volume) for s in inter.solids()) if inter is not None else 0.0
            except Exception as occt_exc:
                # Fallback to exact manifold3d mesh intersection instead of silently returning vol=0.0!
                try:
                    ma = mesh_cache.setdefault(na, _part_to_trimesh(pa))
                    mb = mesh_cache.setdefault(nb, _part_to_trimesh(pb))
                    m_inter = trimesh.boolean.intersection([ma, mb], engine="manifold")
                    vol = float(m_inter.volume) if (m_inter is not None and m_inter.is_watertight) else 0.0
                    warnings_list.append(f"OCCT intersection fallback to manifold3d for ({na}, {nb}): {occt_exc}")
                except Exception as mf_exc:
                    vol = -1.0
                    collisions.append({"pair": [na, nb], "overlap_mm3": None, "error": f"Intersection check failed: {mf_exc}"})
            if vol > 0.05:
                collisions.append({"pair": [na, nb], "overlap_mm3": round(vol, 3)})

    clearances = []
    if clearance_pairs:
        for na, nb in clearance_pairs:
            if na not in parts or nb not in parts:
                continue
            ma = mesh_cache.setdefault(na, _part_to_trimesh(parts[na]))
            mb = mesh_cache.setdefault(nb, _part_to_trimesh(parts[nb]))
            pts_a, _ = trimesh.sample.sample_surface(ma, 6000, seed=42)
            pts_b, _ = trimesh.sample.sample_surface(mb, 6000, seed=43)
            dists, _ = cKDTree(pts_b).query(pts_a, k=1)
            clearances.append({"pair": [na, nb], "min_clearance_mm": round(float(np.min(dists)), 3)})

    # Combined 3D Center of Gravity & Ground Footprint Tipping Margin
    total_mass = 0.0
    mx = my = mz = 0.0
    ground_pts = []
    z_global_min = min(float(p.bounding_box().min.Z) for p in parts.values()) if parts else 0.0

    for name, solid in parts.items():
        vol_cm3 = max(0.0, float(solid.volume) / 1000.0)
        mass_g = vol_cm3 * density_g_cm3
        c = solid.center()
        total_mass += mass_g
        mx += mass_g * float(c.X)
        my += mass_g * float(c.Y)
        mz += mass_g * float(c.Z)
        bb = solid.bounding_box()
        if abs(bb.min.Z - z_global_min) < 0.25:
            tm = mesh_cache.setdefault(name, _part_to_trimesh(solid, tol=0.04))
            low_v = tm.vertices[tm.vertices[:, 2] < z_global_min + 0.25][:, :2]
            if len(low_v) > 0:
                ground_pts.append(low_v)

    cog = (
        round(mx / total_mass, 2) if total_mass > 0 else 0.0,
        round(my / total_mass, 2) if total_mass > 0 else 0.0,
        round(mz / total_mass, 2) if total_mass > 0 else 0.0,
    )

    tipping_margin_mm = None
    if ground_pts:
        all_g = np.vstack(ground_pts)
        if len(all_g) >= 3:
            try:
                hull = ConvexHull(all_g)
                signed_dists = hull.equations[:, 0] * cog[0] + hull.equations[:, 1] * cog[1] + hull.equations[:, 2]
                tipping_margin_mm = round(float(-np.max(signed_dists)), 2)
            except Exception:
                # Collinear / knife-edge contact is unstable -> report -1.0 mm instead of passing!
                tipping_margin_mm = -1.0

    passed = len(collisions) == 0 and (tipping_margin_mm is not None and tipping_margin_mm > 0.0)
    return {
        "part_count": len(parts),
        "collision_count": len(collisions),
        "collisions": collisions,
        "clearances": clearances,
        "warnings": warnings_list,
        "total_solid_mass_g": round(total_mass, 1),
        "cog_mm": {"x": cog[0], "y": cog[1], "z": cog[2]},
        "tipping_margin_mm": tipping_margin_mm,
        "passed": passed,
    }


def make_opengrid_tile(
    cols: int = 4,
    rows: int = 4,
    pitch: float = 28.0,
    thickness: float = 6.8,
    lite: bool = False,
) -> Part:
    """
    Generates an analytic openGrid modular tile (28.0 mm pitch, 13.6 mm cell opening with
    properly positioned 45-deg self-supporting internal locking chamfer steps, grounded at Z=0).
    """
    t = 4.0 if lite else float(thickness)
    w = cols * float(pitch)
    d = rows * float(pitch)
    slot_core = 13.6
    cham_step = 15.6 if not lite else 14.8
    step_h = 1.4

    with BuildPart() as tile:
        Box(w, d, t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        z_edges = tile.part.edges().filter_by(Axis.Z)
        if z_edges:
            chamfer(z_edges, length=1.6)

    # Pre-build centered locking-recess loft and place explicitly via Pos(cx, cy, z)
    # (Fixes build123d 0.13 pitfall where loft([Face(...)]) ignores enclosing Locations!)
    w0 = _rect_wire(slot_core, slot_core, 0.0)
    w1 = _rect_wire(cham_step, cham_step, step_h * 0.5)
    w2 = _rect_wire(slot_core, slot_core, step_h)
    recess_template = loft([Face(w0), Face(w1), Face(w2)], ruled=True)
    recess_z = t - step_h - 0.8

    cutters = None
    for ix in range(cols):
        for iy in range(rows):
            cx = (ix - (cols - 1) * 0.5) * pitch
            cy = (iy - (rows - 1) * 0.5) * pitch
            through = Pos(cx, cy, -0.5) * Box(slot_core, slot_core, t + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
            recess = Pos(cx, cy, recess_z) * recess_template
            cell_cut = through + recess
            cutters = cell_cut if cutters is None else (cutters + cell_cut)

    return align_part_to_bed(tile.part - cutters)


def make_opengrid_snap(
    style: str = "flush",
    clearance: float = 0.18,
    hook_depth: float = 18.0,
    hook_width: float = 8.0,
) -> Part:
    """
    Generates a matching openGrid locking snap ('flush' plug standing at Z=[0..6.2] or
    'hook' J-hook rotated flat on its side so layer lines carry cantilever bending load!).
    """
    body_w = 13.6 - 2.0 * float(clearance)
    snap_h = 6.2
    flange_w = 17.6
    flange_h = 2.0
    stem_h = snap_h - flange_h

    flange = Box(flange_w, flange_w, flange_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
    w0 = _rect_wire(body_w, body_w, 0.0)
    w1 = _rect_wire(body_w + 0.6, body_w + 0.6, stem_h * 0.55)
    w2 = _rect_wire(body_w - 0.6, body_w - 0.6, stem_h)
    # Explicitly place stem loft atop the flange at Z = flange_h!
    stem = Pos(0, 0, flange_h) * loft([Face(w0), Face(w1), Face(w2)], ruled=True)
    part = flange + stem

    if style == "hook":
        arm_len = float(hook_depth)
        arm = Pos(0, 0, 0) * Box(hook_width, flange_w * 0.5 + arm_len, flange_h * 1.4, align=(Align.CENTER, Align.MIN, Align.MIN))
        lip = Pos(0, flange_w * 0.5 + arm_len - 3.6, flange_h * 1.4) * Box(
            hook_width, 3.6, 8.0, align=(Align.CENTER, Align.MIN, Align.MIN)
        )
        part = (part + arm + lip).moved(Location((0, 0, 0), (0, 90, 0)))

    return align_part_to_bed(part)


def auto_nest_parts_on_plates(
    part_paths: list[str],
    bed_size: float = 256.0,
    margin: float = 6.0,
    spacing: float = 5.0,
    exclude_cutter_zone: tuple[float, float] | None = None,
    brim_mm: float = 0.0,
    printer: str = None,
    dual_nozzle: bool = False,
) -> list[dict]:
    """
    2D First-Fit Decreasing shelf packer for Bambu Lab P1S (256x256x250 + 18x28 cutter)
    or X2D (256x256x260 single / 235.5x256x256 dual with left 0..20.5mm main-nozzle strip).
    """
    from printer_profiles import get_envelope, get_printer_spec, normalize_printer_key

    p_key = normalize_printer_key(printer)
    spec = get_printer_spec(p_key)
    env_x, env_y, max_z = get_envelope(p_key, dual_nozzle=dual_nozzle)
    x_min_margin = max(float(margin), float(spec["dual_bed_x_min_mm"]) + 2.0) if (dual_nozzle and spec.get("dual_physical_nozzles")) else float(margin)
    if exclude_cutter_zone is None:
        cz = spec.get("cutter_exclude_xy")
        ex_x, ex_y = (float(cz[0]), float(cz[1])) if cz is not None else (0.0, 0.0)
    else:
        ex_x, ex_y = float(exclude_cutter_zone[0]), float(exclude_cutter_zone[1])

    items = []
    for p in part_paths:
        mesh = trimesh.load(str(p), force="mesh")
        ex, ey, ez = float(mesh.extents[0]), float(mesh.extents[1]), float(mesh.extents[2])
        if ez > max_z:
            raise ValueError(f"Part '{p}' height ({ez:.1f} mm) exceeds {spec['display_name']} printable Z ({max_z:.0f} mm).")
        items.append({"path": str(p), "w": ex + 2.0 * brim_mm, "d": ey + 2.0 * brim_mm, "raw_w": ex, "raw_d": ey})

    items.sort(key=lambda it: max(it["w"], it["d"]), reverse=True)
    x_max_lim = float(bed_size) - float(margin)
    y_max_lim = float(bed_size) - float(margin)

    plates: list[dict] = []

    def _overlaps_cutter(x0: float, y0: float) -> bool:
        return (ex_x > 0.0 and ex_y > 0.0) and (x0 < ex_x + 1.0) and (y0 < ex_y + 1.0)

    def _new_plate() -> dict:
        return {
            "plate_index": len(plates) + 1,
            "parts": [],
            "shelves": [],
            "used_area": 0.0,
        }

    for it in items:
        placed = False
        candidates = [(it["w"], it["d"], 0), (it["d"], it["w"], 90)]
        for pl in plates:
            for shelf in pl["shelves"]:
                y0, sh_h, nx = shelf
                for w, d, rot in candidates:
                    x0 = max(nx, ex_x + 2.0) if _overlaps_cutter(nx, y0) else nx
                    if x0 + w <= x_max_lim and y0 + d <= y_max_lim and d <= sh_h:
                        pl["parts"].append({
                            "path": it["path"],
                            "x_mm": round(x0 + w * 0.5, 2),
                            "y_mm": round(y0 + d * 0.5, 2),
                            "rot_z_deg": rot,
                            "size_xy": [round(it["raw_w"] if rot == 0 else it["raw_d"], 2), round(it["raw_d"] if rot == 0 else it["raw_w"], 2)],
                        })
                        shelf[2] = x0 + w + spacing
                        pl["used_area"] += w * d
                        placed = True
                        break
                if placed:
                    break
            if placed:
                break

        if not placed:
            fresh_plate = _new_plate()
            for pl in plates + [fresh_plate]:
                y_base = margin if not pl["shelves"] else max(s[0] + s[1] + spacing for s in pl["shelves"])
                # Try both shifting X past cutter zone AND shifting Y above cutter zone (fits 240x200 parts!)
                y_options = [y_base]
                if ex_y > 0.0 and y_base < ex_y + 2.0:
                    y_options.append(ex_y + 2.0)
                for y_try in y_options:
                    for w, d, rot in sorted(candidates, key=lambda c: c[1]):
                        x0 = max(x_min_margin, ex_x + 2.0) if _overlaps_cutter(x_min_margin, y_try) else x_min_margin
                        if x0 + w <= x_max_lim and y_try + d <= y_max_lim:
                            if pl is fresh_plate:
                                plates.append(fresh_plate)
                            pl["shelves"].append([y_try, d, x0 + w + spacing])
                            pl["parts"].append({
                                "path": it["path"],
                                "x_mm": round(x0 + w * 0.5, 2),
                                "y_mm": round(y_try + d * 0.5, 2),
                                "rot_z_deg": rot,
                                "size_xy": [round(it["raw_w"] if rot == 0 else it["raw_d"], 2), round(it["raw_d"] if rot == 0 else it["raw_w"], 2)],
                            })
                            pl["used_area"] += w * d
                            placed = True
                            break
                    if placed:
                        break
                if placed:
                    break

        if not placed:
            raise ValueError(f"Part '{it['path']}' ({it['raw_w']:.1f}x{it['raw_d']:.1f} mm) exceeds P1S {bed_size}x{bed_size} mm bed.")

    bed_area = float(bed_size) * float(bed_size)
    return [
        {
            "plate_index": pl["plate_index"],
            "part_count": len(pl["parts"]),
            "utilization_pct": round(100.0 * pl["used_area"] / bed_area, 1),
            "parts": pl["parts"],
        }
        for pl in plates
    ]
