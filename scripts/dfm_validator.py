"""
DFM & Cavity Printability Validator for Bambu Lab P1S
-----------------------------------------------------
Performs deep geometric, topological, and FDM printability diagnostics:
1. Shell & Topology Audit: watertightness, connected components, unmerged overlapping
   boolean shells (via manifold3d), floating debris, trapped internal voids, and genus (holes).
2. Z-Slice Cavity Continuity: slices geometry across Z using shapely polygonization
   (no rtree required) to detect plugged channels/diaphragms, enclosed cavities, and open cups.
3. Internal Ceiling vs External Overhang Analysis: fast NumPy raycasting distinguishes
   build-plate-reachable overhangs from internal ceilings that trap supports.
4. Thin-Wall Nozzle Resolution Check: inward normal raycasting detects walls thinner than
   the configured P1S nozzle extrusion limit (0.4mm: <0.40mm critical, <0.84mm single-wall;
   0.6mm: <0.60mm critical, <1.24mm single-wall). Uses rtree BVH acceleration when available.
5. P1S Hardware Envelope: 256x256x256mm bed + 18x28mm front-left cutter exclusion zone +
   bed adhesion footprint & slenderness (brim recommendation).
"""

import os
import sys
import json
import math
import argparse
from pathlib import Path
import numpy as np
import trimesh
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize

BAMBU_MAX_X = 256.0
BAMBU_MAX_Y = 256.0
BAMBU_MAX_Z = 256.0
CUTTER_EXCLUSION_X_MM = 18.0
CUTTER_EXCLUSION_Y_MM = 28.0
NOZZLE_MIN_WALL_MM = 0.40
RECOMMENDED_MIN_WALL_MM = 0.84  # 2 perimeters @ 0.42mm


def get_nozzle_wall_thresholds(nozzle_mm: float = 0.4) -> tuple[float, float]:
    """Returns (critical_min_wall_mm, recommended_2wall_mm) for 0.2/0.4/0.6/0.8mm P1S nozzles."""
    nz = float(nozzle_mm)
    if abs(nz - 0.2) < 0.05:
        return 0.20, 0.44
    if abs(nz - 0.6) < 0.05:
        return 0.60, 1.24
    if abs(nz - 0.8) < 0.05:
        return 0.80, 1.64
    return 0.40, 0.84


def _raycast_vertical_down(triangles: np.ndarray, origins: np.ndarray) -> np.ndarray:
    """
    Fast vectorized raycast in direction (0, 0, -1) without requiring rtree.
    Returns array of first hit Z distance for each origin (np.inf if no hit).
    """
    n_rays = len(origins)
    hit_dists = np.full(n_rays, np.inf, dtype=np.float64)
    if n_rays == 0 or len(triangles) == 0:
        return hit_dists

    tri_min_x = triangles[:, :, 0].min(axis=1)
    tri_max_x = triangles[:, :, 0].max(axis=1)
    tri_min_y = triangles[:, :, 1].min(axis=1)
    tri_max_y = triangles[:, :, 1].max(axis=1)
    tri_max_z = triangles[:, :, 2].max(axis=1)

    v0 = triangles[:, 0]
    e1 = triangles[:, 1] - v0
    e2 = triangles[:, 2] - v0
    # dir = (0, 0, -1) -> h = cross(dir, e2) = (e2_y, -e2_x, 0)
    hx = e2[:, 1]
    hy = -e2[:, 0]
    det = e1[:, 0] * hx + e1[:, 1] * hy

    valid_det = np.abs(det) > 1e-10

    for i in range(n_rays):
        ox, oy, oz = origins[i]
        cand = (
            valid_det
            & (ox >= tri_min_x) & (ox <= tri_max_x)
            & (oy >= tri_min_y) & (oy <= tri_max_y)
            & (tri_max_z < oz)
        )
        idx = np.nonzero(cand)[0]
        if len(idx) == 0:
            continue

        f = 1.0 / det[idx]
        sx = ox - v0[idx, 0]
        sy = oy - v0[idx, 1]
        sz = oz - v0[idx, 2]

        u = f * (sx * hx[idx] + sy * hy[idx])
        mask_u = (u >= -1e-6) & (u <= 1.0 + 1e-6)
        if not np.any(mask_u):
            continue

        idx = idx[mask_u]
        f = f[mask_u]
        sx, sy, sz = sx[mask_u], sy[mask_u], sz[mask_u]
        u = u[mask_u]

        # q = cross(s, e1)
        qx = sy * e1[idx, 2] - sz * e1[idx, 1]
        qy = sz * e1[idx, 0] - sx * e1[idx, 2]
        qz = sx * e1[idx, 1] - sy * e1[idx, 0]

        # v = f * dot(dir, q) = f * (-qz)
        v = -f * qz
        mask_v = (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        if not np.any(mask_v):
            continue

        idx = idx[mask_v]
        f = f[mask_v]
        qx, qy, qz = qx[mask_v], qy[mask_v], qz[mask_v]

        t = f * (e2[idx, 0] * qx + e2[idx, 1] * qy + e2[idx, 2] * qz)
        pos_t = t[t > 0.02]
        if len(pos_t) > 0:
            hit_dists[i] = float(np.min(pos_t))

    return hit_dists


def _raycast_general(triangles: np.ndarray, origins: np.ndarray, directions: np.ndarray, max_dist: float = 15.0) -> np.ndarray:
    """
    Bounded general Möller-Trumbore raycast for local wall-thickness measurement (no rtree needed).
    Pre-culls triangles to local bounding box [origin, origin + dir * max_dist].
    """
    n_rays = len(origins)
    hit_dists = np.full(n_rays, np.inf, dtype=np.float64)
    if n_rays == 0 or len(triangles) == 0:
        return hit_dists

    tri_min = triangles.min(axis=1)
    tri_max = triangles.max(axis=1)
    v0 = triangles[:, 0]
    e1 = triangles[:, 1] - v0
    e2 = triangles[:, 2] - v0

    for i in range(n_rays):
        orig = origins[i]
        d = directions[i]
        end = orig + d * max_dist
        r_min = np.minimum(orig, end) - 0.05
        r_max = np.maximum(orig, end) + 0.05

        cand = np.all((tri_max >= r_min) & (tri_min <= r_max), axis=1)
        idx = np.nonzero(cand)[0]
        if len(idx) == 0:
            continue

        h = np.cross(d, e2[idx])
        det = np.einsum("ij,ij->i", e1[idx], h)
        valid = np.abs(det) > 1e-10
        if not np.any(valid):
            continue

        idx = idx[valid]
        h = h[valid]
        f = 1.0 / det[valid]
        s = orig - v0[idx]
        u = f * np.einsum("ij,ij->i", s, h)
        valid_u = (u >= -1e-5) & (u <= 1.0 + 1e-5)
        if not np.any(valid_u):
            continue

        idx = idx[valid_u]
        f = f[valid_u]
        s = s[valid_u]
        u = u[valid_u]

        q = np.cross(s, e1[idx])
        v = f * np.dot(q, d)
        valid_v = (v >= -1e-5) & (u + v <= 1.0 + 1e-5)
        if not np.any(valid_v):
            continue

        idx = idx[valid_v]
        f = f[valid_v]
        q = q[valid_v]

        t = f * np.einsum("ij,ij->i", e2[idx], q)
        pos_t = t[(t > 0.015) & (t <= max_dist)]
        if len(pos_t) > 0:
            hit_dists[i] = float(np.min(pos_t))

    return hit_dists


def analyze_shells_and_topology(mesh: trimesh.Trimesh) -> dict:
    """Inspects shells, genus, floating islands, trapped voids, and unmerged boolean overlaps."""
    shells = mesh.split(only_watertight=False)
    shell_count = len(shells)
    floating_debris = 0
    trapped_voids = 0
    overlapping_shells = False
    overlap_volume_mm3 = 0.0
    genus_list = []

    watertight_shells = []
    for s in shells:
        wt = bool(s.is_watertight)
        vol = float(s.volume) if wt else 0.0
        area = float(s.area)
        if area < 2.0 or (wt and 0.0 < abs(vol) < 0.5):
            floating_debris += 1
        if wt and vol < -0.05:
            trapped_voids += 1
        if wt and vol > 0.05:
            watertight_shells.append(s)
            # Euler characteristic for 1 closed orientable shell: chi = 2 - 2*g -> g = 1 - chi/2
            g = int(round(1.0 - (s.euler_number / 2.0)))
            genus_list.append(max(0, g))

    # Check if one shell's bbox is strictly trapped inside a larger shell
    if len(shells) >= 2:
        sorted_s = sorted(shells, key=lambda x: x.area, reverse=True)
        outer_b = sorted_s[0].bounds
        for inner_s in sorted_s[1:]:
            ib = inner_s.bounds
            if np.all(ib[0] > outer_b[0] + 0.2) and np.all(ib[1] < outer_b[1] - 0.2):
                if inner_s.area >= 2.0:
                    trapped_voids += 1

    # Detect unmerged overlapping watertight shells via exact manifold3d boolean union
    if len(watertight_shells) >= 2 and len(mesh.faces) < 250000:
        try:
            sum_vol = sum(float(s.volume) for s in watertight_shells)
            unioned = trimesh.boolean.union(watertight_shells, engine="manifold")
            union_vol = float(unioned.volume)
            diff = sum_vol - union_vol
            if diff > 0.25:
                overlapping_shells = True
                overlap_volume_mm3 = round(diff, 2)
        except Exception:
            pass

    return {
        "shell_count": shell_count,
        "floating_debris_count": floating_debris,
        "trapped_void_count": trapped_voids,
        "overlapping_unmerged_shells": overlapping_shells,
        "overlap_volume_mm3": overlap_volume_mm3,
        "through_holes_genus": sum(genus_list),
        "euler_number": int(mesh.euler_number)
    }


def analyze_z_cavities(mesh: trimesh.Trimesh, num_slices: int = 45) -> dict:
    """
    Sweeps horizontal Z-planes across the part using shapely polygonization.
    Detects hollow cavities, plugged channels (cavity -> solid plug -> cavity), and open containers.
    """
    z_min, z_max = float(mesh.bounds[0][2]), float(mesh.bounds[1][2])
    height = z_max - z_min
    if height < 1.0:
        return {
            "has_internal_cavity": False,
            "is_open_top_container": False,
            "is_open_bottom_cavity": False,
            "plugged_cavity_detected": False,
            "plugged_z_ranges_mm": [],
            "enclosed_cavity_detected": False,
            "max_cavity_diameter_mm": 0.0
        }

    margin = min(0.4, height * 0.03)
    zs = np.linspace(z_min + margin, z_max - margin, num_slices)
    profile = []

    for z in zs:
        try:
            segs_3d = trimesh.intersections.mesh_plane(mesh, plane_normal=[0, 0, 1], plane_origin=[0, 0, float(z)])
            if len(segs_3d) == 0:
                profile.append({"z": round(float(z), 2), "solid_area": 0.0, "cavity_count": 0, "cavity_area": 0.0, "max_hyd_diam": 0.0})
                continue

            lines_2d = [LineString(s[:, :2]) for s in segs_3d if len(s) >= 2]
            noded = shapely.unary_union(shapely.set_precision(lines_2d, 1e-4))
            raw_polys = list(polygonize(noded))
            # Extract unique simple Jordan exterior loops and sort largest enclosed area first
            jordans = []
            for rp in raw_polys:
                ext_p = Polygon(rp.exterior)
                if ext_p.area > 1e-2:
                    if not any(abs(ext_p.area - j.area) < 1e-2 and ext_p.hausdorff_distance(j) < 1e-2 for j in jordans):
                        jordans.append(ext_p)
            jordans.sort(key=lambda p: p.area, reverse=True)

            solid_area = 0.0
            cavity_area = 0.0
            cavity_count = 0
            max_d = 0.0

            for idx, r in enumerate(jordans):
                pt = r.representative_point()
                depth = sum(1 for outer in jordans[:idx] if outer.contains(pt))
                if depth % 2 == 0:
                    solid_area += r.area
                else:
                    solid_area -= r.area
                    if r.area > 4.0:  # Ignore micro pinholes < ~2.2mm diam
                        cavity_count += 1
                        cavity_area += r.area
                        d_equiv = 2.0 * math.sqrt(r.area / math.pi)
                        max_d = max(max_d, d_equiv)

            profile.append({
                "z": round(float(z), 2),
                "solid_area": round(max(0.0, solid_area), 2),
                "cavity_count": cavity_count,
                "cavity_area": round(cavity_area, 2),
                "max_hyd_diam": round(max_d, 2)
            })
        except Exception:
            continue

    if not profile:
        return {
            "has_internal_cavity": False,
            "is_open_top_container": False,
            "is_open_bottom_cavity": False,
            "plugged_cavity_detected": False,
            "plugged_z_ranges_mm": [],
            "enclosed_cavity_detected": False,
            "max_cavity_diameter_mm": 0.0
        }

    # Analyze cavity state sequence along Z (True if notable central/functional cavity > 25 mm^2, i.e. > ~5.6mm diam)
    sig_cav = [p["cavity_area"] > 25.0 for p in profile]
    has_cavity = any(sig_cav)
    max_cav_diam = max((p["max_hyd_diam"] for p in profile), default=0.0)

    is_open_top = bool(sig_cav[-1] or (len(sig_cav) > 1 and sig_cav[-2]))
    is_open_bottom = bool(sig_cav[0] or (len(sig_cav) > 1 and sig_cav[1]))

    # Detect plugged diaphragm inside a channel/cup: Cavity(True) -> Solid Plug(False) -> Cavity(True)
    # OR an open cup that has a solid floor at bottom, large cavity for >40% height, then suddenly gets plugged near top!
    plugged_ranges = []
    n = len(sig_cav)
    i = 0
    while i < n:
        if not sig_cav[i]:
            j = i
            while j < n and not sig_cav[j]:
                j += 1
            # Check if bounded on BOTH sides by significant cavities (classic plugged tube/collar diaphragm!)
            has_below = i > 0 and any(sig_cav[max(0, i - 3):i])
            has_above = j < n and any(sig_cav[j:min(n, j + 3)])
            plug_thick = profile[j - 1]["z"] - profile[i]["z"] if j > i else 0.0
            if has_below and has_above and profile[i]["solid_area"] > 25.0:
                plugged_ranges.append([profile[i]["z"], profile[j - 1]["z"]])
            # Also detect top-plugged cup: bottom floor (solid) -> long hollow cavity (>35% of slices) -> thin top cap (<15% height) -> end
            elif has_below and j == n and sum(sig_cav[:i]) >= int(n * 0.35) and plug_thick < height * 0.20:
                plugged_ranges.append([profile[i]["z"], profile[j - 1]["z"]])
            i = j
        else:
            i += 1

    # Detect fully enclosed internal cavity (solid bottom AND solid top with large hollow interior)
    enclosed_cavity = bool(has_cavity and (not is_open_top) and (not is_open_bottom))

    return {
        "has_internal_cavity": has_cavity,
        "is_open_top_container": bool(has_cavity and is_open_top and not is_open_bottom),
        "is_open_bottom_cavity": bool(has_cavity and is_open_bottom and not is_open_top),
        "is_through_bore": bool(has_cavity and is_open_top and is_open_bottom),
        "plugged_cavity_detected": len(plugged_ranges) > 0,
        "plugged_z_ranges_mm": plugged_ranges,
        "enclosed_cavity_detected": enclosed_cavity,
        "max_cavity_diameter_mm": round(max_cav_diam, 2)
    }


def analyze_overhangs_and_ceilings(mesh: trimesh.Trimesh, overhang_deg: float = 45.0) -> dict:
    """
    Classifies overhangs into:
    - External overhangs (ray straight down reaches Z=0 build plate cleanly).
    - Internal / self-shadowed ceilings (ray straight down hits the part itself).
    """
    z_min = float(mesh.bounds[0][2])
    normals = mesh.face_normals
    areas = mesh.area_faces
    centroids = mesh.triangles_center

    # Ignore bottom layer footprint within 0.6mm of Z_min
    above_bed = centroids[:, 2] > (z_min + 0.60)
    cos_45 = -math.cos(math.radians(overhang_deg))
    cos_65 = -math.cos(math.radians(65.0))

    ovh_mask = above_bed & (normals[:, 2] < cos_45)
    steep_mask = above_bed & (normals[:, 2] < cos_65)

    total_ovh_area = float(np.sum(areas[ovh_mask]))
    steep_ovh_area = float(np.sum(areas[steep_mask]))

    if total_ovh_area < 1.0:
        return {
            "overhang_45_area_mm2": 0.0,
            "steep_overhang_65_area_mm2": 0.0,
            "external_overhang_area_mm2": 0.0,
            "internal_ceiling_area_mm2": 0.0,
            "flat_internal_ceiling_area_mm2": 0.0,
            "needs_external_supports": False,
            "has_risky_internal_ceiling": False
        }

    ovh_indices = np.nonzero(ovh_mask)[0]
    # Sample up to 350 largest overhang faces for fast deterministic raycast
    if len(ovh_indices) > 350:
        order = np.argsort(areas[ovh_indices])[::-1][:350]
        sample_idx = ovh_indices[order]
        scale_factor = total_ovh_area / max(float(np.sum(areas[sample_idx])), 1e-6)
    else:
        sample_idx = ovh_indices
        scale_factor = 1.0

    origins = centroids[sample_idx].copy()
    origins[:, 2] -= 0.025
    dists = _raycast_vertical_down(mesh.triangles, origins)

    hit_self = np.isfinite(dists)
    sample_areas = areas[sample_idx]
    sample_nz = normals[sample_idx, 2]

    internal_area = float(np.sum(sample_areas[hit_self])) * scale_factor
    external_area = max(0.0, total_ovh_area - internal_area)

    # Flat internal ceiling (>70 deg from vertical, i.e. nz < -0.94)
    flat_internal = hit_self & (sample_nz < -0.92)
    flat_internal_area = float(np.sum(sample_areas[flat_internal])) * scale_factor

    needs_ext_supports = external_area > 12.0 and steep_ovh_area > 6.0
    # Flat horizontal internal ceiling > ~250 mm^2 (~18mm diameter unsupported roof) is risky without arch/bridge tuning
    risky_ceiling = flat_internal_area > 250.0

    return {
        "overhang_45_area_mm2": round(total_ovh_area, 1),
        "steep_overhang_65_area_mm2": round(steep_ovh_area, 1),
        "external_overhang_area_mm2": round(external_area, 1),
        "internal_ceiling_area_mm2": round(internal_area, 1),
        "flat_internal_ceiling_area_mm2": round(flat_internal_area, 1),
        "needs_external_supports": bool(needs_ext_supports),
        "has_risky_internal_ceiling": bool(risky_ceiling)
    }


def analyze_wall_thickness(mesh: trimesh.Trimesh, max_samples: int = 800, nozzle_mm: float = 0.4) -> dict:
    """Samples inward surface rays (rtree-accelerated when available) to estimate minimum wall thickness."""
    min_nozzle_w, rec_min_w = get_nozzle_wall_thresholds(nozzle_mm)
    if not mesh.is_watertight or len(mesh.faces) == 0 or len(mesh.faces) > 300000:
        return {
            "sampled": False,
            "nozzle_mm": round(float(nozzle_mm), 2),
            "min_wall_mm": None,
            "p05_wall_mm": None,
            "critical_sub_nozzle_wall": False,
            "thin_wall_warning": False,
            "recommended_min_wall_mm": rec_min_w,
        }

    normals = mesh.face_normals
    areas = mesh.area_faces
    centroids = mesh.triangles_center

    # Prefer vertical/side walls (|nz| < 0.75) where nozzle XY line width matters most
    side_mask = (np.abs(normals[:, 2]) < 0.75) & (areas > 0.05)
    cand_idx = np.nonzero(side_mask)[0]
    if len(cand_idx) < 10:
        cand_idx = np.nonzero(areas > 0.02)[0]
    if len(cand_idx) == 0:
        return {
            "sampled": False,
            "nozzle_mm": round(float(nozzle_mm), 2),
            "min_wall_mm": None,
            "p05_wall_mm": None,
            "critical_sub_nozzle_wall": False,
            "thin_wall_warning": False,
            "recommended_min_wall_mm": rec_min_w,
        }

    rng = np.random.default_rng(42)
    if len(cand_idx) > max_samples:
        probs = areas[cand_idx] / np.sum(areas[cand_idx])
        chosen = rng.choice(cand_idx, size=max_samples, replace=False, p=probs)
    else:
        chosen = cand_idx

    inward_dirs = -normals[chosen]
    origins = centroids[chosen] + inward_dirs * 0.01

    dists = None
    try:
        import rtree  # noqa: F401
        locs, index_ray, _ = mesh.ray.intersects_location(
            ray_origins=origins,
            ray_directions=inward_dirs,
            multiple_hits=False,
        )
        dists = np.full(len(origins), np.inf, dtype=np.float64)
        if len(locs) > 0:
            hit_d = np.linalg.norm(locs - origins[index_ray], axis=1)
            valid_hit = (hit_d > 0.015) & (hit_d <= 12.0)
            for r_idx, d_val in zip(index_ray[valid_hit], hit_d[valid_hit]):
                if d_val < dists[r_idx]:
                    dists[r_idx] = float(d_val)
    except Exception:
        dists = _raycast_general(mesh.triangles, origins, inward_dirs, max_dist=12.0)

    valid_d = dists[np.isfinite(dists)]
    if len(valid_d) == 0:
        return {
            "sampled": True,
            "nozzle_mm": round(float(nozzle_mm), 2),
            "min_wall_mm": 12.0,
            "p05_wall_mm": 12.0,
            "critical_sub_nozzle_wall": False,
            "thin_wall_warning": False,
            "recommended_min_wall_mm": rec_min_w,
        }

    min_w = float(np.min(valid_d))
    p05_w = float(np.percentile(valid_d, 5))
    return {
        "sampled": True,
        "nozzle_mm": round(float(nozzle_mm), 2),
        "min_wall_mm": round(min_w, 3),
        "p05_wall_mm": round(p05_w, 3),
        "critical_sub_nozzle_wall": bool(p05_w < min_nozzle_w),
        "thin_wall_warning": bool(p05_w < rec_min_w),
        "recommended_min_wall_mm": rec_min_w,
    }


def run_dfm_audit(file_path: str, nozzle_mm: float = 0.4) -> tuple[dict, trimesh.Trimesh]:
    """Full DFM & Printability audit for Bambu Lab P1S (0.4mm or 0.6mm nozzle)."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    mesh = trimesh.load(file_path, force="mesh")
    bounds = mesh.bounds
    extents = mesh.extents
    z_min = float(bounds[0][2])

    is_watertight = bool(mesh.is_watertight)
    volume_cm3 = (float(mesh.volume) / 1000.0) if is_watertight else -1.0
    surface_area_cm2 = float(mesh.area) / 100.0

    fits_bed = bool(
        extents[0] <= BAMBU_MAX_X
        and extents[1] <= BAMBU_MAX_Y
        and extents[2] <= BAMBU_MAX_Z
    )
    # Centered on 256x256 PEI plate (origin at center -> plate [0..256]x[0..256])
    cx = (float(bounds[0][0]) + float(bounds[1][0])) * 0.5
    cy = (float(bounds[0][1]) + float(bounds[1][1])) * 0.5
    x_plate_min = 128.0 + (float(bounds[0][0]) - cx)
    y_plate_min = 128.0 + (float(bounds[0][1]) - cy)
    cutter_zone_risk = bool(
        (x_plate_min < CUTTER_EXCLUSION_X_MM and y_plate_min < CUTTER_EXCLUSION_Y_MM)
        or (extents[0] > (BAMBU_MAX_X - CUTTER_EXCLUSION_X_MM) and extents[1] > (BAMBU_MAX_Y - CUTTER_EXCLUSION_Y_MM))
    )
    is_grounded = abs(z_min) < 0.05

    # Bed adhesion footprint at Z_min
    z_centers = mesh.triangles_center[:, 2]
    bed_mask = (z_centers < z_min + 0.35) & (mesh.face_normals[:, 2] < -0.88)
    bed_contact_mm2 = float(np.sum(mesh.area_faces[bed_mask]))
    min_xy = max(min(float(extents[0]), float(extents[1])), 1.0)
    slenderness = float(extents[2]) / min_xy
    needs_brim = bool(bed_contact_mm2 < 120.0 or slenderness > 2.8)

    topo = analyze_shells_and_topology(mesh)
    cavities = analyze_z_cavities(mesh)
    overhangs = analyze_overhangs_and_ceilings(mesh)
    walls = analyze_wall_thickness(mesh, nozzle_mm=nozzle_mm)
    min_nozzle_w, rec_min_w = get_nozzle_wall_thresholds(nozzle_mm)

    issues = []
    warnings = []

    if not fits_bed:
        issues.append(f"Exceeds P1S 256x256x256mm build volume ({extents[0]:.1f}x{extents[1]:.1f}x{extents[2]:.1f}mm).")
    if not is_watertight:
        issues.append("Mesh is non-manifold / not watertight (open boundary edges or inverted normals). Use 'blender_mesh_tools.py surgical-heal'.")
    if is_watertight and volume_cm3 <= 0:
        issues.append("Mesh has negative/zero signed volume (inverted face normals).")
    if not is_grounded:
        warnings.append(f"Part base is not grounded at Z=0 (Zmin={z_min:.3f}mm).")
    if topo["overlapping_unmerged_shells"]:
        issues.append(f"Unmerged overlapping boolean shells detected (overlap={topo['overlap_volume_mm3']} mm3) — will cause slicer Even-Odd voids!")
    if topo["trapped_void_count"] > 0:
        warnings.append(f"Detected {topo['trapped_void_count']} trapped internal void/shell(s).")
    if topo["floating_debris_count"] > 0:
        warnings.append(f"Detected {topo['floating_debris_count']} tiny disconnected floating mesh island(s).")
    if cavities["plugged_cavity_detected"]:
        issues.append(f"PLUGGED CAVITY DETECTED at Z={cavities['plugged_z_ranges_mm']} mm! An internal bore/cup is blocked by a solid diaphragm.")
    if cavities["enclosed_cavity_detected"]:
        warnings.append("Fully enclosed hollow cavity detected: ensure internal roof is self-supporting (<=45 deg arch) and enable 'support_on_build_plate_only'.")
    if overhangs["has_risky_internal_ceiling"]:
        warnings.append(f"Large flat internal ceiling ({overhangs['flat_internal_ceiling_area_mm2']} mm2) over cavity — replace with <=45 deg teardrop/cone arch or sequential bridge.")
    if walls.get("critical_sub_nozzle_wall"):
        issues.append(f"Thin walls ({walls['p05_wall_mm']} mm) below {min_nozzle_w:.2f}mm ({nozzle_mm:.1f}mm nozzle) resolution — walls will vanish in G-code!")
    elif walls.get("thin_wall_warning"):
        warnings.append(f"Thin walls detected (5th-pct={walls['p05_wall_mm']} mm < {rec_min_w:.2f}mm recommended 2-perimeter wall for {nozzle_mm:.1f}mm nozzle).")
    if cutter_zone_risk:
        warnings.append("Large XY footprint approaches P1S front-left 18x28mm filament cutter exclusion zone.")
    if needs_brim:
        warnings.append(f"Small bed contact ({bed_contact_mm2:.1f} mm2) or tall aspect ratio ({slenderness:.1f}x) — enable 5-8mm outer brim.")

    passed = len(issues) == 0 and is_grounded

    report = {
        "file": os.path.basename(file_path),
        "path": os.path.abspath(file_path),
        "nozzle_mm": round(float(nozzle_mm), 2),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.faces),
        "dimensions_mm": {
            "x": round(float(extents[0]), 2),
            "y": round(float(extents[1]), 2),
            "z": round(float(extents[2]), 2)
        },
        "fits_p1s_bed": fits_bed,
        "cutter_zone_risk": cutter_zone_risk,
        "is_watertight": is_watertight,
        "is_grounded_z0": is_grounded,
        "z_min_mm": round(z_min, 4),
        "bed_contact_area_mm2": round(bed_contact_mm2, 1),
        "slenderness_ratio": round(slenderness, 2),
        "needs_brim": needs_brim,
        "volume_cm3": round(volume_cm3, 2) if volume_cm3 > 0 else "N/A (non-manifold)",
        "surface_area_cm2": round(surface_area_cm2, 2),
        "euler_number": topo["euler_number"],
        "topology": topo,
        "cavities": cavities,
        "overhangs": overhangs,
        "walls": walls,
        "issues": issues,
        "warnings": warnings,
        "passed": passed
    }
    return report, mesh


def print_dfm_report(report: dict):
    print("\n================ DFM & CAVITY PRINTABILITY REPORT ================")
    print(f"File:           {report['file']} ({report['faces']} faces)")
    d = report["dimensions_mm"]
    print(f"Dimensions:     {d['x']} x {d['y']} x {d['z']} mm (Fits P1S: {'YES' if report['fits_p1s_bed'] else 'NO!'})")
    print(f"Watertight:     {'YES' if report['is_watertight'] else 'NO (NON-MANIFOLD)'} | Shells: {report['topology']['shell_count']} | Through-Holes (Genus): {report['topology']['through_holes_genus']}")
    z_str = "YES" if report["is_grounded_z0"] else f"NO (Zmin={report['z_min_mm']}mm)"
    print(f"Z=0 Grounded:   {z_str} | Bed Contact: {report['bed_contact_area_mm2']} mm² | Brim: {'RECOMMENDED' if report['needs_brim'] else 'No'}")
    cav = report["cavities"]
    print(f"Cavities:       Hollow={'YES' if cav['has_internal_cavity'] else 'No'} | OpenCup={'YES' if cav['is_open_top_container'] else 'No'} | Plugged={'CRITICAL YES!' if cav['plugged_cavity_detected'] else 'Clean'}")
    ovh = report["overhangs"]
    print(f"Overhangs >45°: Total={ovh['overhang_45_area_mm2']} mm² (External={ovh['external_overhang_area_mm2']} mm², Internal Ceiling={ovh['internal_ceiling_area_mm2']} mm²)")
    if report["walls"].get("sampled"):
        print(f"Wall Thickness: 5th-pct={report['walls']['p05_wall_mm']} mm (Min={report['walls']['min_wall_mm']} mm)")
    if report["issues"]:
        print("\n[CRITICAL BLOCKING ISSUES]:")
        for err in report["issues"]:
            print(f"  [X] {err}")
    if report["warnings"]:
        print("\n[ENGINEERING WARNINGS]:")
        for w in report["warnings"]:
            print(f"  [!] {w}")
    print(f"\nOVERALL VERDICT: {'PASSED [READY FOR BAMBU P1S]' if report['passed'] else 'FAILED / NEEDS FIX'}")
    print("==================================================================\n")


def main():
    parser = argparse.ArgumentParser(description="DFM & Cavity Printability Validator for Bambu Lab P1S")
    parser.add_argument("model", help="Path to STL / 3MF / OBJ file")
    parser.add_argument("--nozzle", type=float, choices=[0.2, 0.4, 0.6, 0.8], default=0.4, help="P1S nozzle diameter in mm (0.2, 0.4, 0.6, or 0.8)")
    parser.add_argument("--json", action="store_true", help="Output structured JSON report")
    args = parser.parse_args()

    report, _ = run_dfm_audit(args.model, nozzle_mm=args.nozzle)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_dfm_report(report)
    sys.exit(0 if report["passed"] else 2)


if __name__ == "__main__":
    main()
