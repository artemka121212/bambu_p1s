"""
Bambu CAD Parametric Modeling Core (build123d & FDM DFM Primitives)
-------------------------------------------------------------------
Builds exact, dimensional engineering parts via build123d / OpenCASCADE for Bambu Lab P1S:
- Aligns B-rep solid to XY center and Z=0 BEFORE export so .step, .stl, and .3mf match identically.
- Enforces the 'Keep-Out Cavity Subtracted Last' pattern to prevent plugged hollow parts.
- Provides calibrated P1S hole shrinkage compensation, brass heat-set insert specs,
  support-free horizontal Teardrop profiles, and upside-down Sequential Sacrificial Counterbores.
"""

import os
import math
import trimesh
from build123d import *
from dfm_validator import run_dfm_audit, print_dfm_report

OUTPUT_MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")

# Empirical XY chord/shrinkage radial compensation (diameter delta in mm) for P1S 0.4mm nozzle
HOLE_DIAMETER_COMPENSATION_MM = {
    "PLA": {
        "clearance_loose": 0.35,   # Free bolt pass-through
        "sliding_fit": 0.22,       # Dowel / smooth shaft
        "press_fit": 0.10,         # Interference press fit
        "self_tap": -0.22          # Direct metric screw thread-forming into plastic
    },
    "PETG": {
        "clearance_loose": 0.40,
        "sliding_fit": 0.26,
        "press_fit": 0.12,
        "self_tap": -0.18
    }
}

# Empirically calibrated assembly clearances (mm) for Black PETG-HF on Bambu Lab P1S
PETG_HF_FIT_CLEARANCES_MM = {
    "dovetail_snug": 0.08,
    "dovetail_tight_test": 0.04,
    "sliding_rail": 0.30,
    "hinge_teardrop_radial": 0.16,
    "snap_pin": 0.15,
    "fdm_45deg_thread_radial": 0.30,
}

# Standard CNC Kitchen / Ruthex style brass heat-set insert pocket dimensions (mm)
HEAT_SET_INSERT_SPECS = {
    "M2":   {"bore_d": 3.2, "lead_in_d": 3.5, "depth": 4.0, "min_boss_od": 6.4},
    "M2.5": {"bore_d": 3.6, "lead_in_d": 3.9, "depth": 5.0, "min_boss_od": 7.0},
    "M3":   {"bore_d": 4.0, "lead_in_d": 4.4, "depth": 5.8, "min_boss_od": 8.0},
    "M4":   {"bore_d": 5.6, "lead_in_d": 6.0, "depth": 7.5, "min_boss_od": 10.0},
    "M5":   {"bore_d": 6.4, "lead_in_d": 6.9, "depth": 9.0, "min_boss_od": 12.0},
}

# Standard metric hex nut nominal dimensions (af = width across flats, h = nut height)
HEX_NUT_SPECS = {
    "M2":   {"af": 4.0, "h": 1.6, "bolt_d": 2.0},
    "M2.5": {"af": 5.0, "h": 2.0, "bolt_d": 2.5},
    "M3":   {"af": 5.5, "h": 2.4, "bolt_d": 3.0},
    "M4":   {"af": 7.0, "h": 3.2, "bolt_d": 4.0},
    "M5":   {"af": 8.0, "h": 4.0, "bolt_d": 5.0},
    "M6":   {"af": 10.0, "h": 5.0, "bolt_d": 6.0},
}


def compensated_hole_radius(nominal_diameter_mm: float, fit: str = "clearance_loose", material: str = "PETG") -> float:
    """Returns P1S-compensated CAD radius for vertical holes < 25mm."""
    mat = "PETG" if "PETG" in material.upper() else "PLA"
    delta = HOLE_DIAMETER_COMPENSATION_MM[mat].get(fit, 0.25)
    return (nominal_diameter_mm + delta) / 2.0


def wall_thickness_for_perimeters(perimeters: int = 3, line_width_mm: float = 0.42) -> float:
    """Returns optimal thin-wall thickness matching exact nozzle perimeter multiples."""
    return round(max(1, perimeters) * line_width_mm, 2)


def finalize_hollow_part(outer_solid: Part, inner_cavity_core: Part) -> Part:
    """
    Golden Rule for Hollow Parts ('Keep-Out Cavity Subtracted Last'):
    Always subtract the internal cavity core AFTER all external collars, ribs,
    chamfers, and ornaments have been unioned onto outer_solid.
    Guarantees 0% risk of internal diaphragm plugs.
    """
    return outer_solid - inner_cavity_core


def make_teardrop_face(radius: float, truncate_bridge: bool = True) -> Face:
    """
    Creates a 2D support-free Teardrop Face in XY (pointing +Y upward) for horizontal bores.
    Uses pure topology constructors (Edge/Wire/Face) so it works cleanly inside or outside BuildPart.
    """
    r = float(radius)
    c45 = r * math.sqrt(0.5)
    peak_y = r * math.sqrt(2.0)

    arc = Edge.make_three_point_arc(Vector(c45, c45, 0), Vector(0, -r, 0), Vector(-c45, c45, 0))
    if truncate_bridge:
        cap_y = r * 1.12
        dx = peak_y - cap_y
        e1 = Edge.make_line(Vector(-c45, c45, 0), Vector(-dx, cap_y, 0))
        e2 = Edge.make_line(Vector(-dx, cap_y, 0), Vector(dx, cap_y, 0))
        e3 = Edge.make_line(Vector(dx, cap_y, 0), Vector(c45, c45, 0))
        return Face(Wire([arc, e1, e2, e3]))
    else:
        e1 = Edge.make_line(Vector(-c45, c45, 0), Vector(0, peak_y, 0))
        e2 = Edge.make_line(Vector(0, peak_y, 0), Vector(c45, c45, 0))
        return Face(Wire([arc, e1, e2]))


def make_sacrificial_counterbore_cutter(
    head_diam: float,
    head_depth: float,
    shaft_diam: float,
    total_depth: float,
    layer_height: float = 0.20
) -> Part:
    """
    Builds a cutter solid (aligned from Z=0 upward) for an upside-down counterbored screw hole
    using 2-layer Sequential Bridging instead of mid-air circular overhangs:
    - [0 .. head_depth]: Cylinder of head_diam
    - [head_depth .. head_depth + lh]: Rectangular bridge slot (head_diam x shaft_diam)
    - [head_depth + lh .. head_depth + 2*lh]: Square bridge slot (shaft_diam x shaft_diam)
    - [head_depth + 2*lh .. total_depth]: Cylinder of shaft_diam
    """
    with BuildPart() as cb:
        Cylinder(radius=head_diam / 2.0, height=head_depth, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, head_depth)):
            Box(head_diam, shaft_diam, layer_height, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, head_depth + layer_height)):
            Box(shaft_diam, shaft_diam, layer_height, align=(Align.CENTER, Align.CENTER, Align.MIN))
        shaft_start = head_depth + 2.0 * layer_height
        if total_depth > shaft_start:
            with Locations((0, 0, shaft_start)):
                Cylinder(
                    radius=shaft_diam / 2.0,
                    height=total_depth - shaft_start,
                    align=(Align.CENTER, Align.CENTER, Align.MIN)
                )
    return cb.part


def make_heat_set_insert_cutter(thread_size: str = "M3", extra_melt_relief_mm: float = 1.2) -> Part:
    """
    Builds a stepped pocket cutter (top at Z=0 extending downward along -Z, or upward from Z=0)
    for brass heat-set threaded inserts with alignment lead-in and bottom melt trap.
    Aligned from Z=0 upward to total pocket depth (subtract from top face after mirroring/locating).
    """
    spec = HEAT_SET_INSERT_SPECS[thread_size.upper()]
    lead_h = 0.8
    main_h = spec["depth"] - lead_h
    with BuildPart() as pocket:
        Cylinder(radius=spec["lead_in_d"] / 2.0, height=lead_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, lead_h)):
            Cylinder(radius=spec["bore_d"] / 2.0, height=main_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, spec["depth"])):
            Cylinder(
                radius=(spec["bore_d"] - 0.5) / 2.0,
                height=extra_melt_relief_mm,
                align=(Align.CENTER, Align.CENTER, Align.MIN)
            )
    return pocket.part


def _snap_z_to_layer(z_mm: float, init_layer_height: float = 0.20, layer_height: float = 0.20) -> float:
    if z_mm <= init_layer_height:
        return round(init_layer_height, 3)
    steps = math.ceil((z_mm - init_layer_height - 1e-6) / max(layer_height, 0.04))
    return round(init_layer_height + steps * layer_height, 3)


def make_embedded_magnet_cavity(
    diam_mm: float = 6.0,
    height_mm: float = 2.0,
    xy_clearance: float = 0.22,
    z_clearance: float = 0.30,
    base_z: float = 0.60,
    layer_height: float = 0.20,
    init_layer_height: float = 0.20,
) -> dict:
    """
    Builds a cylindrical internal pocket cutter (from Z=base_z upward) for embedding a magnet mid-print.
    Returns cutter solid and layer-snapped roof Z for bambu_project_builder.py --pause-at-z.
    """
    cav_d = float(diam_mm) + float(xy_clearance)
    cav_h = float(height_mm) + float(z_clearance)
    roof_z = _snap_z_to_layer(float(base_z) + cav_h, init_layer_height, layer_height)
    actual_h = round(roof_z - float(base_z), 3)
    with BuildPart() as pocket:
        with Locations((0, 0, float(base_z))):
            Cylinder(radius=cav_d / 2.0, height=actual_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return {
        "cutter": pocket.part,
        "pause_z": roof_z,
        "roof_z": roof_z,
        "cavity_diam": round(cav_d, 3),
        "cavity_height": actual_h,
    }


def make_captive_nut_pocket(
    thread_size: str = "M3",
    entry: str = "top_pause",
    material: str = "PETG",
    base_z: float = 1.0,
    slot_length: float = 15.0,
    layer_height: float = 0.20,
    init_layer_height: float = 0.20,
) -> dict:
    """
    Builds a hexagonal captive-nut pocket cutter (either closed top_pause with M400 U1 Z height
    or side_slot slide-in channel along +X).
    """
    spec = HEX_NUT_SPECS[thread_size.upper()]
    xy_clr = 0.22 if "PETG" in material.upper() else 0.18
    nut_af = spec["af"] + xy_clr
    nut_h = spec["h"] + 0.25
    roof_z = _snap_z_to_layer(float(base_z) + nut_h, init_layer_height, layer_height)
    actual_h = round(roof_z - float(base_z), 3)
    circum_r = (nut_af / 2.0) / math.cos(math.pi / 6.0)

    with BuildPart() as pocket:
        with BuildSketch(Plane.XY.offset(float(base_z))):
            RegularPolygon(radius=circum_r, side_count=6)
        extrude(amount=actual_h)
        if entry == "side_slot":
            with Locations((slot_length * 0.5, 0, float(base_z))):
                Box(slot_length, nut_af, actual_h, align=(Align.CENTER, Align.CENTER, Align.MIN))

    return {
        "cutter": pocket.part,
        "pause_z": roof_z if entry == "top_pause" else None,
        "nut_af": round(nut_af, 3),
        "nut_h": actual_h,
        "bolt_clearance_r": compensated_hole_radius(spec["bolt_d"], "clearance_loose", material),
    }


def make_cantilever_snap_fit(
    beam_length: float = 14.0,
    beam_width: float = 5.0,
    base_thick: float = 2.0,
    undercut: float = 1.2,
    material: str = "PETG",
) -> Part:
    """
    Creates a tapered FDM cantilever snap-fit clip (printed flat on its side so layer lines run
    along the beam axis for peak flexural strength). Checks allowable bending strain for PETG/PLA.
    """
    L = float(beam_length)
    t_root = float(base_thick)
    t_tip = max(0.84, round(t_root * 0.55, 2))
    u = float(undercut)
    mat = "PETG" if "PETG" in material.upper() else "PLA"
    max_strain = 0.035 if mat == "PETG" else 0.020
    est_strain = (1.5 * u * t_root / max(L ** 2, 1.0)) / 1.09
    if est_strain > max_strain:
        print(
            f"[!] Snap-fit strain warning ({mat}): estimated strain={est_strain:.4f} > limit {max_strain:.4f}. "
            "Increase beam_length or reduce base_thick/undercut."
        )

    ramp_dx = max(1.2, u * 1.4)
    lock_dx = max(0.8, u * 0.85)
    pts = [
        (0.0, 0.0),
        (L + lock_dx + ramp_dx, 0.0),
        (L + lock_dx, t_tip + u),
        (L, t_tip + u),
        (L, t_tip),
        (0.0, t_root),
    ]
    with BuildPart() as clip:
        with BuildSketch(Plane.XY):
            with BuildLine():
                Polyline(pts, close=True)
            make_face()
        extrude(amount=float(beam_width))
    return align_part_to_bed(clip.part)


def make_pip_hinge(
    total_length: float = 36.0,
    knuckle_od: float = 8.0,
    leaf_width: float = 14.0,
    leaf_thick: float = 3.2,
    clearance: float = 0.32,
    segments: int = 3,
) -> Part:
    """
    Creates a print-in-place self-supporting 2-leaf hinge grounded at Z=0 with internal 45-deg
    conical pins and calibrated P1S air clearance. Returns a Compound of two distinct watertight leaves.
    """
    n_seg = max(3, int(segments) | 1)  # force odd >= 3 for symmetric A-B-A knuckles
    seg_len = (float(total_length) - (n_seg - 1) * float(clearance)) / n_seg
    r_outer = float(knuckle_od) * 0.5
    cone_r = max(1.4, r_outer - 1.6)
    cone_tip_r = max(0.6, cone_r * 0.45)
    pin_h = min(seg_len * 0.42, (cone_r - cone_tip_r) + 0.6)
    z_axis = r_outer
    leaf_gap = r_outer + clearance

    leaf_a_parts = []
    leaf_b_parts = []

    with BuildPart() as plate_a:
        with Locations((-leaf_gap - leaf_width * 0.5, 0, 0)):
            Box(leaf_width, total_length, leaf_thick, align=(Align.CENTER, Align.CENTER, Align.MIN))
    leaf_a_parts.append(plate_a.part)

    with BuildPart() as plate_b:
        with Locations((leaf_gap + leaf_width * 0.5, 0, 0)):
            Box(leaf_width, total_length, leaf_thick, align=(Align.CENTER, Align.CENTER, Align.MIN))
    leaf_b_parts.append(plate_b.part)

    for idx in range(n_seg):
        y0 = -total_length * 0.5 + idx * (seg_len + clearance)
        ym = y0 + seg_len * 0.5
        is_a = (idx % 2 == 0)

        with BuildPart() as kn:
            with Locations((0, ym, z_axis)):
                Cylinder(
                    radius=r_outer,
                    height=seg_len,
                    rotation=(90, 0, 0),
                    align=(Align.CENTER, Align.CENTER, Align.CENTER),
                )
            # Self-supporting bridge web connecting ONLY to its own leaf (never crossing into opposite leaf)
            web_len = leaf_gap + 0.5
            web_cx = -web_len * 0.5 if is_a else web_len * 0.5
            with Locations((web_cx, ym, 0)):
                Box(web_len, seg_len, leaf_thick, align=(Align.CENTER, Align.CENTER, Align.MIN))
            with Locations((0, ym, -2.0)):
                Box(knuckle_od + 2.0, seg_len + 1.0, 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)

        body = kn.part
        if is_a:
            # Leaf A gets recessed female 45-deg cones at ends facing adjacent B knuckles
            # Note: build123d rotation=(-90,0,0) points +Z -> +Y; rotation=(90,0,0) points +Z -> -Y
            if idx > 0:
                with BuildPart() as rec:
                    with Locations((0, y0, z_axis)):
                        Cone(
                            bottom_radius=cone_r + clearance,
                            top_radius=cone_tip_r + clearance * 0.5,
                            height=pin_h + clearance,
                            rotation=(-90, 0, 0),
                            align=(Align.CENTER, Align.CENTER, Align.MIN),
                        )
                body = body - rec.part
            if idx < n_seg - 1:
                with BuildPart() as rec:
                    with Locations((0, y0 + seg_len, z_axis)):
                        Cone(
                            bottom_radius=cone_r + clearance,
                            top_radius=cone_tip_r + clearance * 0.5,
                            height=pin_h + clearance,
                            rotation=(90, 0, 0),
                            align=(Align.CENTER, Align.CENTER, Align.MIN),
                        )
                body = body - rec.part
            leaf_a_parts.append(body)
        else:
            # Leaf B gets protruding male 45-deg cones extending into A's sockets (with axial clearance)
            with BuildPart() as pin_bot:
                with Locations((0, y0, z_axis)):
                    Cone(
                        bottom_radius=cone_r,
                        top_radius=cone_tip_r,
                        height=pin_h,
                        rotation=(90, 0, 0),
                        align=(Align.CENTER, Align.CENTER, Align.MIN),
                    )
            with BuildPart() as pin_top:
                with Locations((0, y0 + seg_len, z_axis)):
                    Cone(
                        bottom_radius=cone_r,
                        top_radius=cone_tip_r,
                        height=pin_h,
                        rotation=(-90, 0, 0),
                        align=(Align.CENTER, Align.CENTER, Align.MIN),
                    )
            leaf_b_parts.append(body + pin_bot.part + pin_top.part)

    solid_a = leaf_a_parts[0]
    for p in leaf_a_parts[1:]:
        solid_a = solid_a + p
    solid_b = leaf_b_parts[0]
    for p in leaf_b_parts[1:]:
        solid_b = solid_b + p

    hinge = Compound(children=[solid_a, solid_b])
    return align_part_to_bed(hinge)


def align_part_to_bed(part: Part) -> Part:
    """Centers B-rep solid on XY=(0,0) and grounds lowest Z face/vertex exactly at Z=0."""
    bb = part.bounding_box()
    cx = (bb.min.X + bb.max.X) / 2.0
    cy = (bb.min.Y + bb.max.Y) / 2.0
    z_min = bb.min.Z
    return part.moved(Location((-cx, -cy, -z_min)))


def export_cad_part(
    part: Part,
    model_name: str,
    target_dir: str = OUTPUT_MODELS_DIR,
    linear_tolerance: float = 0.002,
    angular_tolerance: float = 0.025
) -> dict:
    """
    Aligns B-rep solid to Z=0 FIRST, exports matching .step, facet-free .stl (<=245k faces),
    and .3mf, and runs full DFM & Cavity printability validation.
    """
    from OCP.BRepTools import BRepTools

    os.makedirs(target_dir, exist_ok=True)
    aligned_part = align_part_to_bed(part)

    base_path = os.path.join(target_dir, model_name)
    step_path = f"{base_path}.step"
    stl_path = f"{base_path}.stl"
    mf_path = f"{base_path}.3mf"

    export_step(aligned_part, step_path)
    BRepTools.Clean_s(aligned_part.wrapped)
    export_stl(aligned_part, stl_path, tolerance=linear_tolerance, angular_tolerance=angular_tolerance)

    mesh = trimesh.load(stl_path, force="mesh")
    for alt_lin, alt_ang in ((0.005, 0.045), (0.012, 0.10), (0.020, 0.15)):
        if len(mesh.faces) <= 245000:
            break
        BRepTools.Clean_s(aligned_part.wrapped)
        export_stl(aligned_part, stl_path, tolerance=alt_lin, angular_tolerance=alt_ang)
        mesh = trimesh.load(stl_path, force="mesh")
    mesh.export(mf_path)

    report, _ = run_dfm_audit(stl_path)
    print(f"\n[+] Exported Aligned CAD Model '{model_name}':")
    print(f"    - STEP (B-rep Z=0): {step_path}")
    print(f"    - 3MF  (Mesh Z=0):  {mf_path}")
    print(f"    - STL  (Mesh Z=0):  {stl_path}")
    print_dfm_report(report)

    return {
        "step": step_path,
        "3mf": mf_path,
        "stl": stl_path,
        "report": report
    }


def create_demo_mounting_bracket():
    """Generates a self-supporting parametric mounting bracket for Bambu Lab P1S."""
    m5_r = compensated_hole_radius(5.0, fit="clearance_loose", material="PETG")
    with BuildPart() as bracket:
        Box(80, 40, 6, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations((0, 0, 6)):
            Box(40, 20, 22, align=(Align.CENTER, Align.CENTER, Align.MIN))
        # Vertical M5 mounting holes
        with Locations((-26, 0, 0), (26, 0, 0)):
            Cylinder(radius=m5_r, height=6, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
        # Support-free horizontal Teardrop bore along Y through upright boss (Plane.XZ normal points -Y)
        td_face = Plane.XZ.offset(-10) * Pos(0, 17) * make_teardrop_face(radius=5.5, truncate_bridge=True)
        extrude(td_face, amount=-20, mode=Mode.SUBTRACT)
        # Vertical corner chamfers & 45-deg bed anti-elephant-foot chamfer
        z_edges = bracket.part.edges().filter_by(Axis.Z)
        if z_edges:
            chamfer(z_edges, length=1.5)
        bot_edges = bracket.part.faces().sort_by(Axis.Z)[0].edges()
        if bot_edges:
            chamfer(bot_edges, length=0.6)

    return export_cad_part(bracket.part, "demo_p1s_mounting_bracket")


if __name__ == "__main__":
    create_demo_mounting_bracket()
