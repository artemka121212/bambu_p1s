"""
Smart Auto-Orientation Engine for 3D Printing (Bambu Lab P1S)
-------------------------------------------------------------
Determines physically optimal print orientation on Textured PEI:
1. Enforces real P1S build envelope (256 x 256 x 250 mm printable height) + 45-deg diagonal test!
2. Evaluates strict Z=0 bed contact (<=0.15 mm off bed, <=16 deg tilt) AND CoG support-hull stability!
3. Protects hollow open-top cups/containers & vertical cylindrical threads from upside-down flips!
4. Uses exact overhang angle math (-sin(overhang_deg)) and area-weighted subsampling on dense meshes.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from scipy.spatial import ConvexHull
import trimesh

from dfm_validator import BAMBU_MAX_X, BAMBU_MAX_Y, BAMBU_MAX_Z, analyze_z_cavities
from printer_profiles import get_envelope, get_printer_spec, normalize_printer_key

# P1S printable_height in Bambu Studio base config is 250 mm (even if frame travel is 256 mm)
P1S_PRINTABLE_Z = min(float(BAMBU_MAX_Z), 250.0)


def _cog_outside_base_penalty(rot_v: np.ndarray, faces: np.ndarray, bed_mask: np.ndarray, com_rot: np.ndarray) -> float:
    """Returns a heavy stability penalty if rotated Center of Mass projects outside the bed contact polygon."""
    if not np.any(bed_mask):
        return 4000.0
    base_pts = rot_v[faces[bed_mask]].reshape(-1, 3)[:, :2]
    if len(base_pts) < 3:
        return 3000.0
    try:
        hull = ConvexHull(base_pts)
    except Exception:
        return 2500.0
    # Hull equations: A*x + b <= 0 inside; positive value = distance outside hull
    signed = hull.equations[:, :2] @ com_rot[:2] + hull.equations[:, 2]
    max_out = float(np.max(signed))
    if max_out > 0.0:
        return 1500.0 + max_out * 250.0
    return 0.0


def score_candidate_fast(
    vertices: np.ndarray,
    faces: np.ndarray,
    normals: np.ndarray,
    areas: np.ndarray,
    R: np.ndarray,
    overhang_threshold_deg: float = 45.0,
    center_of_mass: np.ndarray | None = None,
    max_x: float = BAMBU_MAX_X,
    max_y: float = BAMBU_MAX_Y,
    max_z: float = P1S_PRINTABLE_Z,
    has_cutter_zone: bool = True,
) -> dict:
    """
    Vectorized orientation scorer evaluating printer printable envelope (P1S or X2D),
    strict bed contact, CoG stability, overhang area (-sin(deg)), and CoreXY slenderness.
    """
    rot_v = vertices @ R.T
    vmin = rot_v.min(axis=0)
    vmax = rot_v.max(axis=0)
    extents = vmax - vmin

    if extents[0] > max_x or extents[1] > max_y or extents[2] > max_z:
        return {
            "valid": False,
            "cost": 1e12,
            "overhang_area": 1e9,
            "bed_area": 0.0,
            "height": float(extents[2]),
            "slenderness": 99.0,
        }

    rot_normals = normals @ R.T
    z_min = vmin[2]
    face_z = rot_v[faces, 2].mean(axis=1)

    # Strict bed contact: faces within 0.15 mm of Z_min pointing almost straight down (<=16 deg)
    bed_mask = (face_z < (z_min + 0.15)) & (rot_normals[:, 2] < -0.96)
    bed_area = float(np.sum(areas[bed_mask]))

    # Overhang angle theta from vertical => downward normal z < -sin(theta)
    sin_thresh = -float(np.sin(np.radians(overhang_threshold_deg)))
    ovh_mask = (face_z > (z_min + 0.45)) & (rot_normals[:, 2] < sin_thresh)
    overhang_area = float(np.sum(areas[ovh_mask]))

    height = float(extents[2])
    if np.any(bed_mask):
        base_xy = rot_v[faces[bed_mask]].reshape(-1, 3)[:, :2]
        base_span = base_xy.max(axis=0) - base_xy.min(axis=0)
        min_base = max(float(min(base_span[0], base_span[1])), 2.0)
    else:
        min_base = 2.0
    slenderness = height / min_base

    tiny_base_penalty = 5000.0 if bed_area < 25.0 else 0.0
    slender_penalty = max(0.0, slenderness - 2.2) * 180.0
    cog_penalty = 0.0
    if center_of_mass is not None:
        com_rot = center_of_mass @ R.T
        cog_penalty = _cog_outside_base_penalty(rot_v, faces, bed_mask, com_rot)

    # Front-left cutter zone footprint penalty on P1S if part is huge (>220x200 centered)
    cutter_penalty = 300.0 if (has_cutter_zone and extents[0] > 220.0 and extents[1] > 200.0) else 0.0

    cost = (
        (overhang_area * 2.4)
        - (bed_area * 1.6)
        + (height * 0.45)
        + slender_penalty
        + tiny_base_penalty
        + cog_penalty
        + cutter_penalty
    )

    return {
        "valid": True,
        "cost": float(cost),
        "overhang_area": overhang_area,
        "bed_area": bed_area,
        "height": height,
        "slenderness": round(slenderness, 2),
    }


def _build_unique_orthogonal_candidates() -> list[tuple[str, np.ndarray]]:
    """6 unique face-down orientations x rz in (0, 45) for square-bed & diagonal fit without redundant Z spins."""
    base_axes = [
        ("Upright (+Z)", (0, 0)),
        ("Inverted (-Z)", (180, 0)),
        ("Tilt X +90", (90, 0)),
        ("Tilt X -90", (270, 0)),
        ("Tilt Y +90", (0, 90)),
        ("Tilt Y -90", (0, 270)),
    ]
    out: list[tuple[str, np.ndarray]] = []
    for label, (rx, ry) in base_axes:
        for rz in (0, 45):
            T = trimesh.transformations.euler_matrix(
                np.radians(rx), np.radians(ry), np.radians(rz), axes="sxyz"
            )
            tag = label if rz == 0 else f"{label} Diag45"
            out.append((tag, T))
    return out


def find_optimal_orientation(
    mesh: trimesh.Trimesh,
    mode: str = "auto",
    lock_z_axis: bool = False,
    verbose: bool = True,
    printer: str = None,
    dual_nozzle: bool = False,
) -> dict:
    """
    Finds optimal orientation while respecting functional hollow containers, flat pedestals,
    target printer build envelope (P1S or X2D single/dual nozzle), and CoG tipping stability.
    """
    printer_key = normalize_printer_key(printer)
    spec = get_printer_spec(printer_key)
    max_x, max_y, max_z = get_envelope(printer_key, dual_nozzle=dual_nozzle)
    has_cutter = spec.get("cutter_exclude_xy") is not None

    com = np.asarray(mesh.center_mass if mesh.is_watertight else mesh.centroid, dtype=float)
    cav_info = analyze_z_cavities(mesh, num_slices=25)
    identity_R = np.eye(3)
    init_metrics = score_candidate_fast(
        mesh.vertices, mesh.faces, mesh.face_normals, mesh.area_faces, identity_R,
        center_of_mass=com, max_x=max_x, max_y=max_y, max_z=max_z, has_cutter_zone=has_cutter,
    )

    if lock_z_axis:
        if not init_metrics["valid"]:
            raise ValueError(
                f"Part exceeds {spec['display_name']} printable envelope ({max_x:.1f}x{max_y:.0f}x{max_z:.0f} mm) "
                f"with --lock-z active: extents={np.round(mesh.extents, 2).tolist()}"
            )
        if verbose:
            print("[*] Orientation Z-Axis Preserved: User --lock-z")
        m_best = mesh.copy()
        m_best.apply_translation([0, 0, -m_best.bounds[0][2]])
        return {
            "valid": True,
            "desc": "Upright Z-Locked (Cavity/Thread Axis Protected)",
            "cost": init_metrics["cost"],
            "overhang_area": init_metrics["overhang_area"],
            "bed_area": init_metrics["bed_area"],
            "height": init_metrics["height"],
            "matrix": np.eye(4),
            "mesh": m_best,
        }

    if cav_info.get("is_open_top_container") and init_metrics["bed_area"] > 60.0 and init_metrics["valid"]:
        if verbose:
            print("[*] Orientation Z-Axis Preserved: Upright open-top hollow container/cup")
        m_best = mesh.copy()
        m_best.apply_translation([0, 0, -m_best.bounds[0][2]])
        return {
            "valid": True,
            "desc": "Upright Z-Locked (Open-Top Container Protected)",
            "cost": init_metrics["cost"],
            "overhang_area": init_metrics["overhang_area"],
            "bed_area": init_metrics["bed_area"],
            "height": init_metrics["height"],
            "matrix": np.eye(4),
            "mesh": m_best,
        }

    candidates: list[tuple[str, np.ndarray]] = []
    if mode.lower() in ["aesthetic", "figurine", "organic"]:
        candidates.append(("Upright Natural Pose (0 deg)", np.eye(4)))
        if not init_metrics["valid"] or init_metrics["bed_area"] < 150.0 or init_metrics["overhang_area"] > 400.0:
            for p in (-30, -20, -10, 10, 20, 30):
                for r in (-15, 0, 15):
                    T = trimesh.transformations.euler_matrix(np.radians(p), np.radians(r), 0.0)
                    candidates.append((f"Figurine Tilt Pitch={p}deg Roll={r}deg", T))
    else:
        candidates.extend(_build_unique_orthogonal_candidates())
        try:
            hull = mesh.convex_hull
            facet_areas = [float(np.sum(hull.area_faces[f])) for f in hull.facets]
            top_facet_indices = np.argsort(facet_areas)[::-1][:10]
            for idx in top_facet_indices:
                normal = hull.facets_normal[idx]
                R4 = trimesh.geometry.align_vectors(normal, [0, 0, -1])
                candidates.append((f"Hull Facet {idx} ({round(facet_areas[idx], 1)}mm2)", R4))
        except Exception:
            pass

    # Area-weighted subsampling on ultra-dense meshes (>120k faces) so large flat CAD bases are never dropped
    if len(mesh.faces) > 120000:
        rng = np.random.default_rng(0)
        area_arr = np.asarray(mesh.area_faces, dtype=float)
        # Always keep top 5,000 largest faces + random sample of the rest
        top_k = 5000
        order = np.argsort(area_arr)[::-1]
        keep_top = order[:top_k]
        rest = order[top_k:]
        rem_n = min(55000, len(rest))
        sampled_rest = rng.choice(rest, size=rem_n, replace=False)
        f_idx = np.concatenate([keep_top, sampled_rest])
        eval_faces = mesh.faces[f_idx]
        eval_normals = mesh.face_normals[f_idx]
        scale_rest = len(rest) / max(rem_n, 1)
        eval_areas = np.concatenate([area_arr[keep_top], area_arr[sampled_rest] * scale_rest])
    else:
        eval_faces = mesh.faces
        eval_normals = mesh.face_normals
        eval_areas = mesh.area_faces

    best = None
    for desc, T in candidates:
        R = T[:3, :3]
        sc = score_candidate_fast(
            mesh.vertices, eval_faces, eval_normals, eval_areas, R,
            center_of_mass=com, max_x=max_x, max_y=max_y, max_z=max_z, has_cutter_zone=has_cutter,
        )
        if not sc["valid"]:
            continue
        effective_cost = sc["cost"] - (5.0 if np.allclose(R, np.eye(3)) else 0.0)
        if best is None or effective_cost < best["effective_cost"]:
            best = {
                "valid": True,
                "desc": desc,
                "cost": sc["cost"],
                "effective_cost": effective_cost,
                "overhang_area": sc["overhang_area"],
                "bed_area": sc["bed_area"],
                "height": sc["height"],
                "matrix": T,
            }

    if best is None:
        raise ValueError(
            f"No valid orientation fits inside {spec['display_name']} printable envelope "
            f"({max_x:.1f}x{max_y:.0f}x{max_z:.0f} mm). Split the part via assembly_core.py first."
        )

    m_best = mesh.copy()
    m_best.apply_transform(best["matrix"])
    z_min = m_best.bounds[0][2]
    m_best.apply_translation([0, 0, -z_min])
    best["mesh"] = m_best

    if verbose:
        print(f"[*] Optimal Orientation Selected: {best['desc']}")
        print(f"    - Overhang Area (>45 deg): {best['overhang_area']:.1f} mm2")
        print(f"    - Bed Contact (Z=0):       {best['bed_area']:.1f} mm2")
        print(f"    - Part Height (Z):         {best['height']:.1f} mm")

    return best


def auto_orient_and_save(
    input_path: str,
    output_path: str = None,
    mode: str = "auto",
    lock_z_axis: bool = False,
    in_place: bool = False,
    printer: str = None,
    dual_nozzle: bool = False,
):
    """Loads mesh, computes best orientation, grounds Z=0, centers XY, and saves safely."""
    loaded = trimesh.load(input_path)
    if isinstance(loaded, trimesh.Scene):
        mesh = loaded.to_geometry() if hasattr(loaded, "to_geometry") else trimesh.util.concatenate(tuple(loaded.geometry.values()))
    else:
        mesh = loaded
    res = find_optimal_orientation(mesh, mode=mode, lock_z_axis=lock_z_axis, printer=printer, dual_nozzle=dual_nozzle)

    out_m = res["mesh"]
    center_xy = (out_m.bounds[0][:2] + out_m.bounds[1][:2]) / 2.0
    out_m.apply_translation([-center_xy[0], -center_xy[1], 0])

    if output_path is None:
        if in_place:
            output_path = input_path
        else:
            p = Path(input_path)
            output_path = str(p.with_name(f"{p.stem}_oriented.stl"))
    out_m.export(output_path)
    return output_path, res


def main() -> None:
    parser = argparse.ArgumentParser(description="Smart Auto-Orienter for Bambu Lab P1S / X2D")
    parser.add_argument("input", help="Input .stl / .3mf / .obj")
    parser.add_argument("output", nargs="?", default=None, help="Optional output path (defaults to *_oriented.stl)")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer ('p1s' or 'x2d')")
    parser.add_argument("--dual-nozzle", action="store_true", help="Fit inside X2D dual-nozzle common zone")
    parser.add_argument("--mode", choices=["auto", "mechanical", "aesthetic"], default="auto")
    parser.add_argument("--lock-z", action="store_true", help="Lock Z axis (preserve container/thread vertical axis)")
    parser.add_argument("--in-place", action="store_true", help="Overwrite input file in place when output is omitted")
    args = parser.parse_args()

    out, _ = auto_orient_and_save(
        args.input, args.output, mode=args.mode, lock_z_axis=args.lock_z, in_place=args.in_place,
        printer=args.printer, dual_nozzle=args.dual_nozzle,
    )
    print(f"[+] Oriented & grounded model saved to {out}")


if __name__ == "__main__":
    main()
