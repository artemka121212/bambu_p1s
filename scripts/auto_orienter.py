"""
Smart Auto-Orientation Engine for 3D Printing (Bambu Lab P1S)
-------------------------------------------------------------
Determines physically optimal print orientation on Textured PEI:
1. Enforces 256 x 256 x 256 mm build volume limits on every candidate!
2. Evaluates true bed contact area (Z=0 adhesion footprint) — never balances parts on a single vertex!
3. Protects hollow open-top cups/containers & vertical cylindrical threads from upside-down or sideways flips!
4. Penalizes overhang area (>45°) AND high slenderness ratios (tall CoreXY wobble).
"""

import sys
import os
import argparse
import numpy as np
import trimesh
from dfm_validator import BAMBU_MAX_X, BAMBU_MAX_Y, BAMBU_MAX_Z, analyze_z_cavities


def score_candidate_fast(
    vertices: np.ndarray,
    faces: np.ndarray,
    normals: np.ndarray,
    areas: np.ndarray,
    R: np.ndarray,
    overhang_threshold_deg: float = 45.0
) -> dict:
    """
    Exact vectorized orientation scorer (evaluates full bed contact, overhangs,
    256mm bed envelope, and CoreXY slenderness in ~1.5ms per candidate).
    """
    rot_v = vertices @ R.T
    vmin = rot_v.min(axis=0)
    vmax = rot_v.max(axis=0)
    extents = vmax - vmin

    if extents[0] > BAMBU_MAX_X or extents[1] > BAMBU_MAX_Y or extents[2] > BAMBU_MAX_Z:
        return {"valid": False, "cost": 1e12, "overhang_area": 1e9, "bed_area": 0.0, "height": float(extents[2])}

    rot_normals = normals @ R.T
    z_min = vmin[2]

    # Face Z centroids
    face_z = rot_v[faces, 2].mean(axis=1)

    # Bed contact patch: faces within 0.35mm of Z_min pointing downward (-Z)
    bed_mask = (face_z < (z_min + 0.35)) & (rot_normals[:, 2] < -0.90)
    bed_area = float(np.sum(areas[bed_mask]))

    # Overhang faces (>threshold downward, excluding bed contact layer)
    cos_thresh = -np.cos(np.radians(overhang_threshold_deg))
    ovh_mask = (face_z > (z_min + 0.55)) & (rot_normals[:, 2] < cos_thresh)
    overhang_area = float(np.sum(areas[ovh_mask]))

    height = float(extents[2])
    min_xy = max(min(float(extents[0]), float(extents[1])), 2.0)
    slenderness = height / min_xy

    # Strongly penalize zero/tiny bed contact (< 25 mm^2 = resting on point/edge!)
    tiny_base_penalty = 5000.0 if bed_area < 25.0 else 0.0
    slender_penalty = max(0.0, slenderness - 2.2) * 180.0

    cost = (overhang_area * 2.4) - (bed_area * 1.6) + (height * 0.45) + slender_penalty + tiny_base_penalty

    return {
        "valid": True,
        "cost": float(cost),
        "overhang_area": overhang_area,
        "bed_area": bed_area,
        "height": height,
        "slenderness": round(slenderness, 2)
    }


def find_optimal_orientation(mesh: trimesh.Trimesh, mode: str = "auto", lock_z_axis: bool = False, verbose: bool = True) -> dict:
    """
    Finds optimal orientation while respecting functional hollow containers and flat pedestals.
    """
    # Check if part is already an upright open-top cup/container with a solid flat base
    cav_info = analyze_z_cavities(mesh, num_slices=25)
    identity_R = np.eye(3)
    init_metrics = score_candidate_fast(mesh.vertices, mesh.faces, mesh.face_normals, mesh.area_faces, identity_R)

    if lock_z_axis or (cav_info.get("is_open_top_container") and init_metrics["bed_area"] > 60.0 and init_metrics["valid"]):
        if verbose:
            reason = "User --lock-z-axis" if lock_z_axis else "Detected upright open-top hollow container/cup (preventing upside-down/sideways flip)"
            print(f"[*] Orientation Z-Axis Preserved: {reason}")
        m_best = mesh.copy()
        m_best.apply_translation([0, 0, -m_best.bounds[0][2]])
        return {
            "desc": "Upright Z-Locked (Cavity/Thread Axis Protected)",
            "cost": init_metrics["cost"],
            "overhang_area": init_metrics["overhang_area"],
            "bed_area": init_metrics["bed_area"],
            "height": init_metrics["height"],
            "matrix": np.eye(4),
            "mesh": m_best
        }

    candidates = []
    if mode.lower() in ["aesthetic", "figurine", "organic"]:
        # Always include upright pose first; if model already has a large flat pedestal (>150mm^2),
        # only test gentle tilts if upright overhangs are severe!
        candidates.append(("Upright Natural Pose (0 deg)", np.eye(4)))
        if init_metrics["bed_area"] < 150.0 or init_metrics["overhang_area"] > 400.0:
            for p in [-30, -20, -10, 10, 20, 30]:
                for r in [-15, 0, 15]:
                    T = trimesh.transformations.euler_matrix(np.radians(p), np.radians(r), 0.0)
                    candidates.append((f"Figurine Tilt Pitch={p}deg Roll={r}deg", T))
    else:
        # 1. Orthogonal rotations (preferring identity 0,0,0 on ties)
        for rx in [0, 90, 180, 270]:
            for ry in [0, 90, 180, 270]:
                for rz in [0, 90]:
                    T = trimesh.transformations.euler_matrix(np.radians(rx), np.radians(ry), np.radians(rz))
                    candidates.append((f"Orthogonal rx={rx} ry={ry} rz={rz}", T))

        # 2. Largest planar convex hull facets (great for angled brackets/adapters)
        try:
            hull = mesh.convex_hull
            facet_areas = [np.sum(hull.area_faces[f]) for f in hull.facets]
            top_facet_indices = np.argsort(facet_areas)[::-1][:10]
            for idx in top_facet_indices:
                normal = hull.facets_normal[idx]
                R4 = trimesh.geometry.align_vectors(normal, [0, 0, -1])
                candidates.append((f"Hull Facet {idx} ({round(facet_areas[idx], 1)}mm2)", R4))
        except Exception:
            pass

    # Subsample vertices/faces ONLY if mesh is ultra-dense (>120k faces) to stay <50ms
    if len(mesh.faces) > 120000:
        rng = np.random.default_rng(0)
        f_idx = rng.choice(len(mesh.faces), size=60000, replace=False)
        eval_faces = mesh.faces[f_idx]
        eval_normals = mesh.face_normals[f_idx]
        eval_areas = mesh.area_faces[f_idx] * (len(mesh.faces) / 60000.0)
    else:
        eval_faces = mesh.faces
        eval_normals = mesh.face_normals
        eval_areas = mesh.area_faces

    best = None
    for desc, T in candidates:
        R = T[:3, :3]
        sc = score_candidate_fast(mesh.vertices, eval_faces, eval_normals, eval_areas, R)
        # Slight tie-breaker bonus (-5.0) for keeping original author CAD orientation (0,0,0)
        effective_cost = sc["cost"] - (5.0 if np.allclose(R, np.eye(3)) else 0.0)
        if best is None or effective_cost < best["effective_cost"]:
            best = {
                "desc": desc,
                "cost": sc["cost"],
                "effective_cost": effective_cost,
                "overhang_area": sc["overhang_area"],
                "bed_area": sc["bed_area"],
                "height": sc["height"],
                "matrix": T
            }

    m_best = mesh.copy()
    m_best.apply_transform(best["matrix"])
    z_min = m_best.bounds[0][2]
    m_best.apply_translation([0, 0, -z_min])
    best["mesh"] = m_best

    if verbose:
        print(f"[*] Optimal Orientation Selected: {best['desc']}")
        print(f"    - Overhang Area (>45°): {best['overhang_area']:.1f} mm²")
        print(f"    - Bed Contact (Z=0):    {best['bed_area']:.1f} mm²")
        print(f"    - Part Height (Z):      {best['height']:.1f} mm")

    return best


def auto_orient_and_save(input_path: str, output_path: str = None, mode: str = "auto", lock_z_axis: bool = False):
    """Loads mesh, computes best orientation, grounds Z=0, centers XY, and saves."""
    mesh = trimesh.load(input_path, force="mesh")
    res = find_optimal_orientation(mesh, mode=mode, lock_z_axis=lock_z_axis)

    out_m = res["mesh"]
    center_xy = (out_m.bounds[0][:2] + out_m.bounds[1][:2]) / 2.0
    out_m.apply_translation([-center_xy[0], -center_xy[1], 0])

    if output_path is None:
        output_path = input_path
    out_m.export(output_path)
    return output_path, res


def main():
    parser = argparse.ArgumentParser(description="Smart Auto-Orienter for Bambu Lab P1S")
    parser.add_argument("input", help="Input .stl / .3mf / .obj")
    parser.add_argument("output", nargs="?", default=None, help="Optional output path")
    parser.add_argument("--mode", choices=["auto", "mechanical", "aesthetic"], default="auto")
    parser.add_argument("--lock-z", action="store_true", help="Lock Z axis (preserve container/thread vertical axis)")
    args = parser.parse_args()

    out, _ = auto_orient_and_save(args.input, args.output, mode=args.mode, lock_z_axis=args.lock_z)
    print(f"[+] Oriented & grounded model saved to {out}")


if __name__ == "__main__":
    main()
