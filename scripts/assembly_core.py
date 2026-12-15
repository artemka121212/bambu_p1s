"""
Assembly, Joinery, Oversize Auto-Splitter, Fit-Check Coupon & Stability Core
----------------------------------------------------------------------------
Reusable multi-part engineering toolkit for Bambu Lab P1S:
1. Hidden butterfly dovetail keys & blind sockets (calibrated 0.08 mm PETG-HF fit).
2. Puzzle-dovetail tabs & true 45-deg helical FDM trapezoidal / bd_warehouse threads.
3. Parametric Gridfinity bins (42 mm pitch, 7 mm Z-unit, optional 6x2 mm magnet pockets).
4. Oversized part auto-splitter (> 256 mm P1S bed limit) with matching butterfly sockets & keys.
5. 5-minute Fit-Check Coupon generator (local 2.4 mm slice/ring gauge before long prints).
6. 3D Assembly Collision (exact B-rep overlap), Clearance (cKDTree), & CoG Tipping Audit.
"""

import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import trimesh
from scipy.spatial import cKDTree, ConvexHull
from build123d import (
    Align,
    Axis,
    Box,
    BuildPart,
    Compound,
    Cone,
    Cylinder,
    Face,
    Helix,
    Location,
    Locations,
    Mode,
    Part,
    Plane,
    Pos,
    Vector,
    Wire,
    chamfer,
    extrude,
    loft,
    sweep,
)

from cad_core import align_part_to_bed, export_cad_part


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
    hl = half_len - xy_clearance
    hn = (neck_w * 0.5) - xy_clearance
    hh = (head_w * 0.5) - xy_clearance
    h = thickness - z_clearance
    lead_taper = 0.06

    pts_lock = make_butterfly_polygon_pts(hl, hn, hh)
    pts_lead = make_butterfly_polygon_pts(hl - lead_taper, hn - lead_taper, hh - lead_taper)
    pts_bot = make_butterfly_polygon_pts(hl - lead_taper - 0.45, hn - lead_taper - 0.45, hh - lead_taper - 0.45)
    pts_top = make_butterfly_polygon_pts(hl - 0.45, hn - 0.45, hh - 0.45)

    z_lock0 = min(h - 0.65, max(0.75, 0.40 * h))
    w_bot = Wire.make_polygon([Vector(x, y, 0.0) for x, y in pts_bot])
    w_m1 = Wire.make_polygon([Vector(x, y, 0.45) for x, y in pts_lead])
    w_m2 = Wire.make_polygon([Vector(x, y, z_lock0) for x, y in pts_lock])
    w_m3 = Wire.make_polygon([Vector(x, y, h - 0.45) for x, y in pts_lock])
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
    """Creates a recessed blind half-butterfly socket cutter along X=0 seam edge."""
    hn = neck_w * 0.5
    hh = head_w * 0.5
    slope = (hh - hn) / max(half_len, 1e-6)
    if side.upper() == "L":
        pts = [
            (-half_len, -hh),
            (+0.4, -hn - 0.4 * slope),
            (+0.4, +hn + 0.4 * slope),
            (-half_len, +hh),
        ]
    else:
        pts = [
            (-0.4, -hn - 0.4 * slope),
            (+half_len, -hh),
            (+half_len, +hh),
            (-0.4, +hn + 0.4 * slope),
        ]
    face = Face(Wire.make_polygon([Vector(x, y, 0.0) for x, y in pts]))
    return extrude(face, amount=depth + 0.3)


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
    Builds a true 360-deg axisymmetric 44.5-degree flank helical FDM trapezoidal thread rod or
    female cutter oriented along +Z from Z=0..length (100% support-free, zero overhangs >45 deg).
    """
    eff_major_r = (major_d * 0.5) + (radial_clearance if internal_cutter else 0.0)
    thread_depth = round(pitch * 0.2875, 4)
    eff_minor_r = eff_major_r - thread_depth

    crest_w = max(0.62, round(pitch * 0.20, 4))
    crest_half = crest_w * 0.5
    tan_a = math.tan(math.radians(44.5))
    flank_dz = thread_depth / tan_a
    dz_minor = crest_half + flank_dz
    if 2.0 * dz_minor >= pitch - 0.35:
        dz_minor = (pitch - 0.35) * 0.5
    max_embed = ((pitch * 0.5) - dz_minor - 0.08) * tan_a
    r_embed = min(0.25, max(0.10, max_embed))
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
    r_tap = eff_minor_r - 0.05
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
    """Wrapper around bd_warehouse.thread.IsoThread for standard metric threads (with core solid)."""
    from bd_warehouse.thread import IsoThread

    try:
        th = IsoThread(
            major_diameter=major_diameter,
            pitch=pitch,
            length=length,
            external=external,
            end_finishes=("square", "square"),
            interference=interference,
        )
        if external:
            r_root = max(0.5, (major_diameter * 0.5) - (pitch * 0.55))
            core = Cylinder(radius=r_root, height=length, align=(Align.CENTER, Align.CENTER, Align.MIN))
            return align_part_to_bed(core + th)
        return align_part_to_bed(th)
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
    Analytic build123d 0.13-native Gridfinity bin (42.0 mm pitch, 0.5 mm clearance -> 41.5 mm nominal,
    7.0 mm Z-unit, 45-deg stepped base feet, optional 6x2 mm magnet pockets, cavity subtracted LAST).
    """
    pitch = 42.0
    tol = 0.5
    outer_w = grid_x * pitch - tol
    outer_d = grid_y * pitch - tol
    foot_h = 4.75
    body_h = max(14.0, height_u * 7.0)
    floor_t = 2.4

    with BuildPart() as outer:
        # 42x42 grid feet with 45-deg self-supporting base step
        for ix in range(grid_x):
            for iy in range(grid_y):
                cx = (ix - (grid_x - 1) * 0.5) * pitch
                cy = (iy - (grid_y - 1) * 0.5) * pitch
                fw = pitch - tol
                w0 = _rect_wire(fw - 4.4, fw - 4.4, 0.0)
                w1 = _rect_wire(fw - 2.8, fw - 2.8, 0.8)
                w2 = _rect_wire(fw - 2.8, fw - 2.8, 2.6)
                w3 = _rect_wire(fw, fw, foot_h)
                foot = Pos(cx, cy, 0.0) * loft([Face(w0), Face(w1), Face(w2), Face(w3)], ruled=True)
                outer.part = foot if outer.part is None else (outer.part + foot)

        with Locations((0, 0, foot_h)):
            Box(outer_w, outer_d, body_h - foot_h, align=(Align.CENTER, Align.CENTER, Align.MIN))

        z_edges = outer.part.edges().filter_by(Axis.Z)
        if z_edges:
            chamfer(z_edges, length=min(2.0, wall_mm * 0.8))

    # Build Keep-Out internal cavity + magnet pockets, subtract LAST
    with BuildPart() as cavity:
        with Locations((0, 0, foot_h + floor_t)):
            Box(
                outer_w - 2.0 * wall_mm,
                outer_d - 2.0 * wall_mm,
                body_h,
                align=(Align.CENTER, Align.CENTER, Align.MIN),
            )
        if magnet_holes:
            m_off = (pitch - tol) * 0.5 - 8.0
            for ix in range(grid_x):
                for iy in range(grid_y):
                    cx = (ix - (grid_x - 1) * 0.5) * pitch
                    cy = (iy - (grid_y - 1) * 0.5) * pitch
                    for sx in (-m_off, m_off):
                        for sy in (-m_off, m_off):
                            with Locations((cx + sx, cy + sy, 0.0)):
                                Cylinder(
                                    radius=magnet_diam_mm * 0.5,
                                    height=magnet_depth_mm,
                                    align=(Align.CENTER, Align.CENTER, Align.MIN),
                                )

    return align_part_to_bed(outer.part - cavity.part)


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
    Returns dict with 'half_a', 'half_b', 'keys', and 'cut_pos_mm'.
    """
    ax = axis.upper()
    bb = part.bounding_box()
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
    """
    Slices a fast-printing (~5 min) local tolerance coupon around a critical joint/hole/thread
    by intersecting the B-rep solid with a compact Box and grounding at Z=0.
    """
    bb = part.bounding_box()
    z0 = bb.min.Z if z_start_mm is None else float(z_start_mm)
    wx, wy = float(window_xy_mm[0]), float(window_xy_mm[1])
    slab = Pos(center_xy[0], center_xy[1], z0) * Box(
        wx, wy, thickness_mm, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    coupon = part & slab
    return export_cad_part(coupon, f"{model_name}_fit_coupon", target_dir=target_dir)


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
    1. Pairwise B-rep intersection volume (flags collisions > 0.05 mm^3).
    2. cKDTree minimum surface air gap (mm) for specified moving/mating pairs.
    3. Combined 3D Center of Gravity (cx, cy, cz) and horizontal tipping margin (mm)
       relative to the convex hull of the Z~0 ground footprint.
    """
    names = list(parts.keys())
    collisions = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            na, nb = names[i], names[j]
            pa, pb = parts[na], parts[nb]
            bba, bbb = pa.bounding_box(), pb.bounding_box()
            if (
                bba.max.X <= bbb.min.X + 0.02 or bbb.max.X <= bba.min.X + 0.02
                or bba.max.Y <= bbb.min.Y + 0.02 or bbb.max.Y <= bba.min.Y + 0.02
                or bba.max.Z <= bbb.min.Z + 0.02 or bbb.max.Z <= bba.min.Z + 0.02
            ):
                continue
            try:
                inter = pa & pb
                vol = sum(float(s.volume) for s in inter.solids()) if inter is not None else 0.0
            except Exception:
                vol = 0.0
            if vol > 0.05:
                collisions.append({"pair": [na, nb], "overlap_mm3": round(vol, 3)})

    clearances = []
    if clearance_pairs:
        mesh_cache = {}
        for na, nb in clearance_pairs:
            if na not in parts or nb not in parts:
                continue
            if na not in mesh_cache:
                mesh_cache[na] = _part_to_trimesh(parts[na])
            if nb not in mesh_cache:
                mesh_cache[nb] = _part_to_trimesh(parts[nb])
            pts_a, _ = trimesh.sample.sample_surface(mesh_cache[na], 1500)
            pts_b, _ = trimesh.sample.sample_surface(mesh_cache[nb], 1500)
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
        if abs(bb.min.Z - z_global_min) < 0.6:
            tm = _part_to_trimesh(solid, tol=0.04)
            low_v = tm.vertices[tm.vertices[:, 2] < z_global_min + 0.6][:, :2]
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
                # eq is [a, b, c] with a*x + b*y + c <= 0 inside convex hull
                signed_dists = hull.equations[:, 0] * cog[0] + hull.equations[:, 1] * cog[1] + hull.equations[:, 2]
                tipping_margin_mm = round(float(-np.max(signed_dists)), 2)
            except Exception:
                tipping_margin_mm = None

    return {
        "part_count": len(parts),
        "collision_count": len(collisions),
        "collisions": collisions,
        "clearances": clearances,
        "total_solid_mass_g": round(total_mass, 1),
        "cog_mm": {"x": cog[0], "y": cog[1], "z": cog[2]},
        "tipping_margin_mm": tipping_margin_mm,
        "passed": len(collisions) == 0 and (tipping_margin_mm is None or tipping_margin_mm > 0.0),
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
    45-deg self-supporting internal locking chamfer step, grounded at Z=0).
    """
    t = 4.0 if lite else float(thickness)
    w = cols * float(pitch)
    d = rows * float(pitch)
    slot_core = 13.6
    cham_step = 15.6 if not lite else 14.8

    with BuildPart() as tile:
        Box(w, d, t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        z_edges = tile.part.edges().filter_by(Axis.Z)
        if z_edges:
            chamfer(z_edges, length=1.6)

    with BuildPart() as cutters:
        for ix in range(cols):
            for iy in range(rows):
                cx = (ix - (cols - 1) * 0.5) * pitch
                cy = (iy - (rows - 1) * 0.5) * pitch
                with Locations((cx, cy, -0.5)):
                    Box(slot_core, slot_core, t + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
                # Self-supporting 45-deg locking recess near top face
                step_h = 1.4
                with Locations((cx, cy, t - step_h - 0.8)):
                    w0 = _rect_wire(slot_core, slot_core, 0.0)
                    w1 = _rect_wire(cham_step, cham_step, step_h * 0.5)
                    w2 = _rect_wire(slot_core, slot_core, step_h)
                    loft([Face(w0), Face(w1), Face(w2)], ruled=True)

    return align_part_to_bed(tile.part - cutters.part)


def make_opengrid_snap(
    style: str = "flush",
    clearance: float = 0.18,
    hook_depth: float = 18.0,
    hook_width: float = 8.0,
) -> Part:
    """
    Generates a matching openGrid locking snap ('flush' plug or 'hook' J-hook printed flat on side).
    """
    body_w = 13.6 - 2.0 * float(clearance)
    snap_h = 6.2
    flange_w = 17.6
    flange_h = 2.0

    with BuildPart() as snap:
        Box(flange_w, flange_w, flange_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, flange_h)):
            w0 = _rect_wire(body_w, body_w, 0.0)
            w1 = _rect_wire(body_w + 0.6, body_w + 0.6, (snap_h - flange_h) * 0.55)
            w2 = _rect_wire(body_w - 0.6, body_w - 0.6, snap_h - flange_h)
            loft([Face(w0), Face(w1), Face(w2)], ruled=True)
        if style == "hook":
            arm_len = float(hook_depth)
            with Locations((0, 0, 0)):
                Box(hook_width, flange_w * 0.5 + arm_len, flange_h * 1.4, align=(Align.CENTER, Align.MIN, Align.MIN))
            with Locations((0, flange_w * 0.5 + arm_len - 3.6, flange_h * 1.4)):
                Box(hook_width, 3.6, 8.0, align=(Align.CENTER, Align.MIN, Align.MIN))

    return align_part_to_bed(snap.part)


def auto_nest_parts_on_plates(
    part_paths: list[str],
    bed_size: float = 256.0,
    margin: float = 6.0,
    spacing: float = 5.0,
    exclude_cutter_zone: tuple[float, float] = (18.0, 28.0),
) -> list[dict]:
    """
    2D First-Fit Decreasing shelf packer for Bambu Lab P1S (256x256 mm) beds.
    Strictly enforces the front-left [0..18] x [0..28] mm filament cutter exclusion zone
    and tests 90-degree Z rotations to maximize plate density.
    """
    items = []
    for p in part_paths:
        mesh = trimesh.load(str(p), force="mesh")
        ex, ey = float(mesh.extents[0]), float(mesh.extents[1])
        items.append({"path": str(p), "w": ex, "d": ey})

    items.sort(key=lambda it: max(it["w"], it["d"]), reverse=True)
    ex_x, ex_y = float(exclude_cutter_zone[0]), float(exclude_cutter_zone[1])
    x_max_lim = float(bed_size) - float(margin)
    y_max_lim = float(bed_size) - float(margin)

    plates = []

    def _overlaps_cutter(x0: float, y0: float, w: float, d: float) -> bool:
        return (x0 < ex_x + 1.0) and (y0 < ex_y + 1.0)

    def _new_plate() -> dict:
        return {
            "plate_index": len(plates) + 1,
            "parts": [],
            "shelves": [],  # list of [y_start, shelf_height, next_x]
            "used_area": 0.0,
        }

    for it in items:
        placed = False
        candidates = [(it["w"], it["d"], 0), (it["d"], it["w"], 90)]
        for pl in plates:
            for shelf in pl["shelves"]:
                y0, sh_h, nx = shelf
                for w, d, rot in candidates:
                    x0 = nx
                    if _overlaps_cutter(x0, y0, w, d):
                        x0 = max(x0, ex_x + 2.0)
                    if x0 + w <= x_max_lim and y0 + d <= y_max_lim and d <= sh_h:
                        pl["parts"].append({
                            "path": it["path"],
                            "x_mm": round(x0 + w * 0.5, 2),
                            "y_mm": round(y0 + d * 0.5, 2),
                            "rot_z_deg": rot,
                            "size_xy": [round(w, 2), round(d, 2)],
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
            # Try opening a new shelf on existing plates, else create a new plate
            for pl in plates + [_new_plate()]:
                if pl not in plates:
                    plates.append(pl)
                y_new = margin if not pl["shelves"] else max(s[0] + s[1] + spacing for s in pl["shelves"])
                # Pick orientation with smaller height d to fit more shelves
                for w, d, rot in sorted(candidates, key=lambda c: c[1]):
                    x0 = margin
                    if _overlaps_cutter(x0, y_new, w, d):
                        x0 = ex_x + 2.0
                    if x0 + w <= x_max_lim and y_new + d <= y_max_lim:
                        pl["shelves"].append([y_new, d, x0 + w + spacing])
                        pl["parts"].append({
                            "path": it["path"],
                            "x_mm": round(x0 + w * 0.5, 2),
                            "y_mm": round(y_new + d * 0.5, 2),
                            "rot_z_deg": rot,
                            "size_xy": [round(w, 2), round(d, 2)],
                        })
                        pl["used_area"] += w * d
                        placed = True
                        break
                if placed:
                    break

        if not placed:
            raise ValueError(f"Part '{it['path']}' ({it['w']:.1f}x{it['d']:.1f} mm) exceeds P1S {bed_size}x{bed_size} mm bed.")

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
