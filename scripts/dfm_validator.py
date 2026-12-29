"""
DFM & Cavity Printability Validator for Bambu Lab P1S
-----------------------------------------------------
Performs deep geometric, topological, and FDM printability diagnostics:
1. Shell & Topology Audit: watertightness, connected components, unmerged overlapping
   boolean shells (via manifold3d), floating debris, trapped voids (no double-count), and Euler check.
2. Per-Bore Z-Slice Cavity Continuity: adaptive Z-slicing with spatial XY overlap tracking
   distinguishes true plugged mid-bore diaphragms from intentional Gridfinity magnet holes / hollow shells.
3. Exact Overhang & Internal Ceiling Analysis: true -sin(angle) overhang classification,
   fixed downward raycast (tri_min_z < oz) with rtree BVH, and area-weighted sampling.
4. Thin-Wall Nozzle Resolution Check: offset-compensated (+0.01 mm) multi-hit inward raycasting
   across vertical & horizontal walls (gracefully subsamples >300k-face meshes without skipping!).
5. P1S Hardware Envelope: 256 x 256 x 250 mm printable volume + 18x28 mm front-left cutter zone
   checked on actual XY geometry, strict bed contact (<=0.15 mm), and brim recommendation.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize
import trimesh

from printer_profiles import get_envelope, get_printer_spec, normalize_printer_key

BAMBU_MAX_X = 256.0
BAMBU_MAX_Y = 256.0
BAMBU_MAX_Z = 250.0  # Synced with Bambu Studio P1S base config printable_height = 250 mm
CUTTER_EXCLUSION_X_MM = 18.0
CUTTER_EXCLUSION_Y_MM = 28.0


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


def slice_mesh_z_polygons(mesh: trimesh.Trimesh, z: float, snap_tol: float = 1e-4) -> tuple[float, list[Polygon]]:
    """
    Shared Z-plane cross-section polygonizer returning (solid_area_mm2, list_of_cavity_polygons).
    Used by dfm_validator.py, render_2d_blueprint.py, and reverse_engineer.py for 100% consistency.
    """
    segs_3d = trimesh.intersections.mesh_plane(mesh, plane_normal=[0, 0, 1], plane_origin=[0, 0, float(z)])
    if len(segs_3d) == 0:
        return 0.0, []

    lines_2d = [LineString(s[:, :2]) for s in segs_3d if len(s) >= 2]
    if not lines_2d:
        return 0.0, []

    noded = shapely.unary_union(shapely.set_precision(lines_2d, snap_tol))
    raw_polys = list(polygonize(noded))
    jordans: list[Polygon] = []
    for rp in raw_polys:
        ext_p = Polygon(rp.exterior)
        if ext_p.area > 1e-2:
            if not any(abs(ext_p.area - j.area) < 1e-2 and ext_p.hausdorff_distance(j) < 1e-2 for j in jordans):
                jordans.append(ext_p)
    jordans.sort(key=lambda p: p.area, reverse=True)

    solid_area = 0.0
    cav_polys: list[Polygon] = []
    for idx, r in enumerate(jordans):
        pt = r.representative_point()
        depth = sum(1 for outer in jordans[:idx] if outer.contains(pt))
        if depth % 2 == 0:
            solid_area += r.area
        else:
            solid_area -= r.area
            if r.area > 4.0:
                cav_polys.append(r)

    return max(0.0, solid_area), cav_polys


def _raycast_vertical_down(triangles: np.ndarray, origins: np.ndarray, mesh: trimesh.Trimesh | None = None) -> np.ndarray:
    """
    Exact raycast in direction (0, 0, -1). Uses rtree BVH when available; fallback Möller-Trumbore
    properly culls by tri_min_z < oz (NOT tri_max_z < oz) so sloped walls below rays are never skipped!
    """
    n_rays = len(origins)
    hit_dists = np.full(n_rays, np.inf, dtype=np.float64)
    if n_rays == 0 or len(triangles) == 0:
        return hit_dists

    if mesh is not None:
        try:
            import rtree  # noqa: F401
            dirs = np.tile(np.array([[0.0, 0.0, -1.0]]), (n_rays, 1))
            locs, index_ray, _ = mesh.ray.intersects_location(
                ray_origins=origins, ray_directions=dirs, multiple_hits=True
            )
            if len(locs) > 0:
                dz = origins[index_ray, 2] - locs[:, 2]
                valid = dz > 0.02
                for r_idx, d_val in zip(index_ray[valid], dz[valid]):
                    if d_val < hit_dists[r_idx]:
                        hit_dists[r_idx] = float(d_val)
            return hit_dists
        except Exception:
            pass

    tri_min_x = triangles[:, :, 0].min(axis=1)
    tri_max_x = triangles[:, :, 0].max(axis=1)
    tri_min_y = triangles[:, :, 1].min(axis=1)
    tri_max_y = triangles[:, :, 1].max(axis=1)
    tri_min_z = triangles[:, :, 2].min(axis=1)

    v0 = triangles[:, 0]
    e1 = triangles[:, 1] - v0
    e2 = triangles[:, 2] - v0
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
            & (tri_min_z < oz)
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

        idx, f, sx, sy, sz, u = idx[mask_u], f[mask_u], sx[mask_u], sy[mask_u], sz[mask_u], u[mask_u]
        qx = sy * e1[idx, 2] - sz * e1[idx, 1]
        qy = sz * e1[idx, 0] - sx * e1[idx, 2]
        qz = sx * e1[idx, 1] - sy * e1[idx, 0]

        v = -f * qz
        mask_v = (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        if not np.any(mask_v):
            continue

        idx, f, qx, qy, qz = idx[mask_v], f[mask_v], qx[mask_v], qy[mask_v], qz[mask_v]
        t = f * (e2[idx, 0] * qx + e2[idx, 1] * qy + e2[idx, 2] * qz)
        pos_t = t[t > 0.02]
        if len(pos_t) > 0:
            hit_dists[i] = float(np.min(pos_t))

    return hit_dists


def _raycast_general(triangles: np.ndarray, origins: np.ndarray, directions: np.ndarray, max_dist: float = 15.0) -> np.ndarray:
    """Bounded Möller-Trumbore raycast fallback when rtree is unavailable."""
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

        idx, h, f = idx[valid], h[valid], 1.0 / det[valid]
        s = orig - v0[idx]
        u = f * np.einsum("ij,ij->i", s, h)
        valid_u = (u >= -1e-5) & (u <= 1.0 + 1e-5)
        if not np.any(valid_u):
            continue

        idx, f, s, u = idx[valid_u], f[valid_u], s[valid_u], u[valid_u]
        q = np.cross(s, e1[idx])
        v = f * np.dot(q, d)
        valid_v = (v >= -1e-5) & (u + v <= 1.0 + 1e-5)
        if not np.any(valid_v):
            continue

        idx, f, q = idx[valid_v], f[valid_v], q[valid_v]
        t = f * np.einsum("ij,ij->i", e2[idx], q)
        pos_t = t[(t > 0.015) & (t <= max_dist)]
        if len(pos_t) > 0:
            hit_dists[i] = float(np.min(pos_t))

    return hit_dists


def analyze_shells_and_topology(mesh: trimesh.Trimesh) -> dict:
    """Inspects shells, Euler invariant, genus, floating debris, trapped voids, and boolean overlaps."""
    shells = mesh.split(only_watertight=False)
    shell_count = len(shells)
    floating_debris = 0
    trapped_voids = 0
    overlapping_shells = False
    overlap_volume_mm3 = 0.0
    genus_list: list[int] = []
    euler_valid = True

    watertight_shells = []
    neg_vol_indices: set[int] = set()
    for idx_s, s in enumerate(shells):
        wt = bool(s.is_watertight)
        vol = float(s.volume) if wt else 0.0
        area = float(s.area)
        # Only flag tiny disconnected islands as debris when multiple shells exist
        if shell_count > 1 and (area < 2.0 or (wt and 0.0 < abs(vol) < 0.5)):
            floating_debris += 1
        if wt and vol < -0.05:
            trapped_voids += 1
            neg_vol_indices.add(idx_s)
        if wt and vol > 0.05:
            watertight_shells.append(s)
            chi = int(s.euler_number)
            if chi % 2 != 0 or chi > 2:
                euler_valid = False
            g = (2 - chi) // 2 if chi <= 2 else 0
            genus_list.append(max(0, g))

    # Check enclosed positive-volume shells without double-counting negative-volume voids
    if len(shells) >= 2:
        indexed_s = sorted(enumerate(shells), key=lambda pair: pair[1].area, reverse=True)
        outer_s = indexed_s[0][1]
        outer_b = outer_s.bounds
        for orig_idx, inner_s in indexed_s[1:]:
            if orig_idx in neg_vol_indices:
                continue
            ib = inner_s.bounds
            if np.all(ib[0] > outer_b[0] + 0.2) and np.all(ib[1] < outer_b[1] - 0.2):
                if inner_s.area >= 2.0:
                    try:
                        # True containment check (avoids false positives on parts sitting in a U-frame AABB)
                        pt = inner_s.vertices[0:1]
                        if outer_s.is_watertight and bool(outer_s.contains(pt)[0]):
                            trapped_voids += 1
                    except Exception:
                        pass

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
        "euler_number": int(mesh.euler_number),
        "euler_valid": bool(euler_valid and mesh.is_watertight),
    }


def analyze_z_cavities(mesh: trimesh.Trimesh, num_slices: int = 45) -> dict:
    """
    Sweeps adaptive horizontal Z-planes across the part and tracks per-bore XY polygon overlap.
    Catches true plugged mid-bore diaphragms (same XY bore below & above a solid plug) without
    false-positiving bottom Gridfinity magnet holes below a solid bin floor or hollow shells!
    """
    empty_res = {
        "has_internal_cavity": False,
        "is_open_top_container": False,
        "is_open_bottom_cavity": False,
        "is_through_bore": False,
        "plugged_cavity_detected": False,
        "plugged_z_ranges_mm": [],
        "enclosed_cavity_detected": False,
        "max_cavity_diameter_mm": 0.0,
        "bore_track_count": 0,
        "failed_slices": 0,
        "indeterminate": False,
    }
    z_min, z_max = float(mesh.bounds[0][2]), float(mesh.bounds[1][2])
    height = z_max - z_min
    if height < 1.0:
        return empty_res

    eff_slices = max(int(num_slices), min(110, int(math.ceil(height / 2.2))))
    # Sample strictly near bottom and top boundaries (0.15 mm) so thin intact floors/roofs
    # (e.g. 0.6 mm / 1.0 mm) are always probed directly rather than skipped by interior slices (R5).
    edge_margin = min(0.15, height * 0.02)
    zs = np.linspace(z_min + edge_margin, z_max - edge_margin, eff_slices)
    profile = []
    failed_slices = 0

    for z in zs:
        sliced_ok = False
        for dz_try in (0.0, 0.013, -0.013, 0.031, -0.031):
            z_try = float(z) + dz_try
            if z_try <= z_min + 1e-4 or z_try >= z_max - 1e-4:
                continue
            try:
                solid_area, cav_polys = slice_mesh_z_polygons(mesh, z_try)
                cav_area = sum(p.area for p in cav_polys)
                max_d = max((2.0 * math.sqrt(p.area / math.pi) for p in cav_polys), default=0.0)
                profile.append({
                    "z": round(float(z), 2),
                    "solid_area": round(solid_area, 2),
                    "cavity_count": len(cav_polys),
                    "cavity_area": round(cav_area, 2),
                    "max_hyd_diam": round(max_d, 2),
                    "polys": cav_polys,
                })
                sliced_ok = True
                break
            except Exception:
                continue
        if not sliced_ok:
            failed_slices += 1

    if not profile:
        empty_res["failed_slices"] = failed_slices
        empty_res["indeterminate"] = failed_slices > 0
        return empty_res

    # Significant single bore (> 25 mm^2, i.e., > ~5.6 mm diameter) — NOT sum of 4 tiny holes!
    sig_polys = [[p for p in row["polys"] if p.area > 25.0] for row in profile]
    sig_cav = [len(ps) > 0 for ps in sig_polys]
    has_cavity = any(sig_cav)
    max_cav_diam = max((p["max_hyd_diam"] for p in profile), default=0.0)

    # A valid solid boundary sample at z_min+edge_margin / z_max-edge_margin MUST NOT be
    # overridden by the next interior slice (fixes thin 0.6–1.0 mm closed floor false through-bore! R5).
    is_open_top = bool(sig_cav[-1])
    is_open_bottom = bool(sig_cav[0])

    # Track each independent bore spatially across Z planes so an open neighbor bore NEVER masks a plugged bore!
    n = len(profile)
    tracks: list[dict] = []

    def _same_bore(pa, pb) -> bool:
        if not pa.intersects(pb):
            return False
        inter = pa.intersection(pb).area
        if inter <= 12.0:
            return False
        iou = inter / max(pa.union(pb).area, 1e-6)
        return iou >= 0.25

    for idx_z, row_ps in enumerate(sig_polys):
        for poly in row_ps:
            matched_track = None
            best_iou = 0.0
            for tr in tracks:
                rep_p = tr["rep_poly"]
                if _same_bore(poly, rep_p):
                    iou = poly.intersection(rep_p).area / max(poly.union(rep_p).area, 1e-6)
                    if iou > best_iou:
                        best_iou = iou
                        matched_track = tr
            if matched_track is None:
                tracks.append({"rep_poly": poly, "present": {idx_z}})
            else:
                matched_track["present"].add(idx_z)

    def _connects_adjacent(pa, pb) -> bool:
        """True when two opening polygons on neighboring Z planes share a continuous fluid/bore connection (H09/V03)."""
        if not pa.intersects(pb):
            return False
        inter = pa.intersection(pb).area
        if inter <= 12.0:
            return False
        min_a = max(min(pa.area, pb.area), 1e-6)
        return (inter / min_a) >= 0.50

    # Build adjacent-plane directed connectivity: (z_idx, poly_idx) -> [(z_idx + 1, next_poly_idx), ...]
    adj_up: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for k in range(n - 1):
        for a_i, pa in enumerate(sig_polys[k]):
            nbrs = [
                (k + 1, b_i)
                for b_i, pb in enumerate(sig_polys[k + 1])
                if _connects_adjacent(pa, pb)
            ]
            if nbrs:
                adj_up[(k, a_i)] = nbrs

    def _has_connected_path(start_nodes: list[tuple[int, int]], target_nodes: set[tuple[int, int]], max_z_idx: int) -> bool:
        """BFS upward along adjacent-plane opening overlaps strictly up to max_z_idx (V03)."""
        if not start_nodes or not target_nodes:
            return False
        queue = list(start_nodes)
        visited = set(start_nodes)
        while queue:
            cur = queue.pop(0)
            if cur in target_nodes:
                return True
            if cur[0] >= max_z_idx:
                continue
            for nxt in adj_up.get(cur, ()):
                if nxt not in visited and nxt[0] <= max_z_idx:
                    visited.add(nxt)
                    queue.append(nxt)
        return False

    # True through-bore requires an actual connected opening path linking the near-bottom
    # boundary section (idx 0) all the way to the near-top boundary section (idx n-1) (V03/R5)!
    bot_starts = [(0, p_i) for p_i in range(len(sig_polys[0]))]
    top_targets = {(n - 1, p_i) for p_i in range(len(sig_polys[n - 1]))}
    has_connected_through_bore = bool(has_cavity and _has_connected_path(bot_starts, top_targets, n - 1))

    plugged_ranges: list[list[float]] = []
    seen_ranges: set[tuple[float, float]] = set()
    for tr in tracks:
        rep_poly = tr["rep_poly"]
        # First find candidate gaps strictly between slices where THIS bore track itself exists
        # (prevents small bottom Gridfinity magnet holes from pairing with a huge upper bin cavity).
        own_pres = [k in tr["present"] for k in range(n)]
        i = 0
        while i < n:
            if not own_pres[i]:
                j = i
                while j < n and not own_pres[j]:
                    j += 1
                if i > 0 and j < n:
                    # A stepped channel bridges [i..j-1] ONLY if a connected path links slice (i-1)
                    # through adjacent overlapping openings to slice j (offset blind bores fail this! V03).
                    starts_gap = [
                        (i - 1, p_i)
                        for p_i, p in enumerate(sig_polys[i - 1])
                        if _same_bore(p, rep_poly)
                    ]
                    targets_gap = {
                        (j, p_i)
                        for p_i, p in enumerate(sig_polys[j])
                        if _same_bore(p, rep_poly)
                    }
                    is_bridged = _has_connected_path(starts_gap, targets_gap, j)
                    if not is_bridged and any(profile[k]["solid_area"] > 25.0 for k in range(i, j)):
                        rng = (profile[i]["z"], profile[j - 1]["z"])
                        if rng not in seen_ranges:
                            seen_ranges.add(rng)
                            plugged_ranges.append([rng[0], rng[1]])
                i = j
            else:
                i += 1
    plugged_ranges.sort()

    enclosed_cavity = bool(has_cavity and (not is_open_top) and (not is_open_bottom))
    # Any unrecoverable failed Z-section makes cavity continuity indeterminate (H09)
    indeterminate = failed_slices > 0

    return {
        "has_internal_cavity": has_cavity,
        "is_open_top_container": bool(has_cavity and is_open_top and not is_open_bottom),
        "is_open_bottom_cavity": bool(has_cavity and is_open_bottom and not is_open_top),
        "is_through_bore": has_connected_through_bore,
        "plugged_cavity_detected": len(plugged_ranges) > 0,
        "plugged_z_ranges_mm": plugged_ranges,
        "enclosed_cavity_detected": enclosed_cavity,
        "max_cavity_diameter_mm": round(max_cav_diam, 2),
        "bore_track_count": len(tracks),
        "failed_slices": failed_slices,
        "indeterminate": indeterminate,
    }


def analyze_overhangs_and_ceilings(mesh: trimesh.Trimesh, overhang_deg: float = 45.0) -> dict:
    """
    Classifies overhangs using exact -sin(overhang_deg) geometry (angle measured from vertical):
    - External overhangs (ray straight down reaches Z=0 build plate cleanly).
    - Internal / self-shadowed ceilings (ray straight down hits the part itself).
    """
    z_min = float(mesh.bounds[0][2])
    normals = mesh.face_normals
    areas = mesh.area_faces
    centroids = mesh.triangles_center

    above_bed = centroids[:, 2] > (z_min + 0.25)
    # Overhang angle theta from vertical: vertical wall nz=0 (0 deg), horizontal ceiling nz=-1 (90 deg)
    # Therefore overhanging > theta deg corresponds to nz < -sin(theta)!
    sin_thresh = -math.sin(math.radians(float(overhang_deg)))
    sin_65 = -math.sin(math.radians(65.0))

    ovh_mask = above_bed & (normals[:, 2] < sin_thresh)
    steep_mask = above_bed & (normals[:, 2] < sin_65)

    total_ovh_area = float(np.sum(areas[ovh_mask]))
    steep_ovh_area = float(np.sum(areas[steep_mask]))

    if total_ovh_area < 1.0:
        return {
            "overhang_45_area_mm2": 0.0,
            "steep_overhang_65_area_mm2": 0.0,
            "external_overhang_area_mm2": 0.0,
            "external_steep_overhang_65_area_mm2": 0.0,
            "internal_ceiling_area_mm2": 0.0,
            "flat_internal_ceiling_area_mm2": 0.0,
            "needs_external_supports": False,
            "has_risky_internal_ceiling": False,
        }

    ovh_indices = np.nonzero(ovh_mask)[0]
    # Unbiased area-weighted deterministic sampling (never drops small curved overhang facets!)
    if len(ovh_indices) > 500:
        rng = np.random.default_rng(42)
        probs = areas[ovh_indices] / max(float(np.sum(areas[ovh_indices])), 1e-9)
        sample_idx = rng.choice(ovh_indices, size=500, replace=False, p=probs)
        sample_weights = np.full(len(sample_idx), total_ovh_area / len(sample_idx), dtype=np.float64)
    else:
        sample_idx = ovh_indices
        sample_weights = areas[sample_idx]

    origins = centroids[sample_idx].copy()
    origins[:, 2] -= 0.025
    dists = _raycast_vertical_down(mesh.triangles, origins, mesh=mesh)

    hit_self = np.isfinite(dists)
    sample_nz = normals[sample_idx, 2]

    internal_area = float(np.sum(sample_weights[hit_self]))
    external_area = max(0.0, total_ovh_area - internal_area)
    ext_steep_area = float(np.sum(sample_weights[(~hit_self) & (sample_nz < sin_65)]))

    # Flat internal ceiling (>68 deg from vertical, nz < -0.927)
    flat_internal_area = float(np.sum(sample_weights[hit_self & (sample_nz < -0.927)]))

    needs_ext_supports = external_area > 12.0 and ext_steep_area > 6.0
    risky_ceiling = flat_internal_area > 250.0

    return {
        "overhang_45_area_mm2": round(total_ovh_area, 1),
        "steep_overhang_65_area_mm2": round(steep_ovh_area, 1),
        "external_overhang_area_mm2": round(external_area, 1),
        "external_steep_overhang_65_area_mm2": round(ext_steep_area, 1),
        "internal_ceiling_area_mm2": round(internal_area, 1),
        "flat_internal_ceiling_area_mm2": round(flat_internal_area, 1),
        "needs_external_supports": bool(needs_ext_supports),
        "has_risky_internal_ceiling": bool(risky_ceiling),
    }


def analyze_wall_thickness(mesh: trimesh.Trimesh, max_samples: int = 800, nozzle_mm: float = 0.4) -> dict:
    """
    Samples inward surface rays (offset-compensated by +0.01 mm, multi-hit grazing filter,
    area-weighted quantiles) across both vertical walls and horizontal diaphragms, even on >300k-face meshes.
    """
    min_nozzle_w, rec_min_w = get_nozzle_wall_thresholds(nozzle_mm)
    if not mesh.is_watertight or len(mesh.faces) == 0:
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

    # Subsample gracefully for dense meshes (never silently skip >300k!)
    eff_samples = min(max_samples, 400 if len(mesh.faces) > 250000 else max_samples)
    rng = np.random.default_rng(42)
    if len(cand_idx) > eff_samples:
        probs = areas[cand_idx] / np.sum(areas[cand_idx])
        chosen = rng.choice(cand_idx, size=eff_samples, replace=False, p=probs)
        weights = np.ones(len(chosen), dtype=np.float64)
    else:
        chosen = cand_idx
        weights = areas[chosen].astype(np.float64)

    inward_dirs = -normals[chosen]
    offset_mm = 0.01
    origins = centroids[chosen] + inward_dirs * offset_mm

    dists = None
    try:
        import rtree  # noqa: F401
        locs, index_ray, _ = mesh.ray.intersects_location(
            ray_origins=origins,
            ray_directions=inward_dirs,
            multiple_hits=True,
        )
        dists = np.full(len(origins), np.inf, dtype=np.float64)
        if len(locs) > 0:
            hit_d = np.linalg.norm(locs - origins[index_ray], axis=1) + offset_mm
            valid_hit = (hit_d > 0.025) & (hit_d <= 12.0)
            for r_idx, d_val in zip(index_ray[valid_hit], hit_d[valid_hit]):
                if d_val < dists[r_idx]:
                    dists[r_idx] = float(d_val)
    except Exception:
        raw_d = _raycast_general(mesh.triangles, origins, inward_dirs, max_dist=12.0)
        dists = raw_d + offset_mm

    finite_mask = np.isfinite(dists)
    valid_d = dists[finite_mask]
    valid_w = weights[finite_mask]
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

    order = np.argsort(valid_d)
    sd = valid_d[order]
    cw = np.cumsum(valid_w[order])
    cw /= max(cw[-1], 1e-9)
    p05_w = float(np.interp(0.05, cw, sd))
    min_w = float(sd[0])

    return {
        "sampled": True,
        "nozzle_mm": round(float(nozzle_mm), 2),
        "min_wall_mm": round(min_w, 3),
        "p05_wall_mm": round(p05_w, 3),
        "critical_sub_nozzle_wall": bool(p05_w < min_nozzle_w - 1e-4),
        "thin_wall_warning": bool(p05_w < rec_min_w - 1e-4),
        "recommended_min_wall_mm": rec_min_w,
    }


def run_dfm_audit(
    file_path: str,
    nozzle_mm: float = 0.4,
    printer: str = None,
    dual_nozzle: bool = False,
    allow_multi_shell: bool = False,
) -> tuple[dict, trimesh.Trimesh]:
    """Full DFM & Printability audit for Bambu Lab P1S or X2D (0.2 / 0.4 / 0.6 / 0.8 mm nozzle)."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    printer_key = normalize_printer_key(printer)
    spec = get_printer_spec(printer_key)
    max_x, max_y, max_z = get_envelope(printer_key, dual_nozzle=dual_nozzle)
    cutter_xy = spec.get("cutter_exclude_xy")
    aux_strip_x = float(spec.get("aux_only_strip_x_mm", 0.0) or 0.0)

    mesh = trimesh.load(file_path, force="mesh")
    bounds = mesh.bounds
    extents = mesh.extents
    z_min = float(bounds[0][2])

    is_watertight = bool(mesh.is_watertight)
    volume_cm3 = (float(mesh.volume) / 1000.0) if is_watertight else -1.0
    surface_area_cm2 = float(mesh.area) / 100.0

    fits_bed = bool(
        extents[0] <= max_x
        and extents[1] <= max_y
        and extents[2] <= max_z
    )

    cx = (float(bounds[0][0]) + float(bounds[1][0])) * 0.5
    cy = (float(bounds[0][1]) + float(bounds[1][1])) * 0.5
    in_plate_coords = bool(bounds[0][0] >= -1.0 and bounds[0][1] >= -1.0 and bounds[1][0] <= spec["bed_x_mm"] + 1.0 and bounds[1][1] <= spec["bed_y_mm"] + 1.0)
    cutter_zone_risk = False
    if cutter_xy is not None:
        ex_x, ex_y = float(cutter_xy[0]), float(cutter_xy[1])
        vx_c = mesh.vertices[:, 0] - cx + spec["bed_x_mm"] * 0.5
        vy_c = mesh.vertices[:, 1] - cy + spec["bed_y_mm"] * 0.5
        cutter_centered = bool(np.any((vx_c < ex_x) & (vy_c < ex_y)))
        cutter_placed = bool(
            in_plate_coords
            and np.any((mesh.vertices[:, 0] < ex_x) & (mesh.vertices[:, 1] < ex_y))
        )
        cutter_zone_risk = cutter_centered or cutter_placed
    elif dual_nozzle and aux_strip_x > 0.0 and in_plate_coords:
        cutter_zone_risk = bool(np.any(mesh.vertices[:, 0] < aux_strip_x))

    is_grounded = abs(z_min) < 0.05

    # Strict bed contact footprint (<=0.15 mm off bed, <=16 deg tilt)
    z_centers = mesh.triangles_center[:, 2]
    bed_mask = (z_centers < z_min + 0.15) & (mesh.face_normals[:, 2] < -0.96)
    bed_contact_mm2 = float(np.sum(mesh.area_faces[bed_mask]))
    min_xy = max(min(float(extents[0]), float(extents[1])), 1.0)
    slenderness = float(extents[2]) / min_xy
    needs_brim = bool(bed_contact_mm2 < 120.0 or slenderness > 2.8)

    topo = analyze_shells_and_topology(mesh)
    cavities = analyze_z_cavities(mesh)
    overhangs = analyze_overhangs_and_ceilings(mesh)
    walls = analyze_wall_thickness(mesh, nozzle_mm=nozzle_mm)
    min_nozzle_w, rec_min_w = get_nozzle_wall_thresholds(nozzle_mm)

    issues: list[str] = []
    warnings: list[str] = []

    if not fits_bed:
        mode_lbl = " dual-nozzle" if (dual_nozzle and spec.get("dual_physical_nozzles")) else ""
        issues.append(f"Exceeds {spec['display_name']}{mode_lbl} {max_x:.1f}x{max_y:.0f}x{max_z:.0f}mm printable volume ({extents[0]:.1f}x{extents[1]:.1f}x{extents[2]:.1f}mm).")
    if not is_watertight:
        issues.append("Mesh is non-manifold / not watertight (open boundary edges or inverted normals). Use 'blender_mesh_tools.py surgical-heal'.")
    if is_watertight and volume_cm3 <= 0:
        issues.append("Mesh has negative/zero signed volume (inverted face normals).")
    if not is_grounded:
        issues.append(f"Part base is not grounded at Z=0 (Zmin={z_min:.3f}mm).")
    if topo["overlapping_unmerged_shells"]:
        issues.append(f"Unmerged overlapping boolean shells detected (overlap={topo['overlap_volume_mm3']} mm3) -- will cause slicer Even-Odd voids!")
    if not allow_multi_shell and topo["shell_count"] != 1:
        issues.append(
            f"Disconnected multi-shell mesh detected (shell_count={topo['shell_count']}; "
            "standalone print requires shell_count == 1, or pass --allow-multi-shell for intentional assemblies)."
        )
    if topo["trapped_void_count"] > 0:
        warnings.append(f"Detected {topo['trapped_void_count']} trapped internal void/shell(s).")
    if topo["floating_debris_count"] > 0:
        warnings.append(f"Detected {topo['floating_debris_count']} tiny disconnected floating mesh island(s).")
    if cavities["plugged_cavity_detected"]:
        issues.append(f"PLUGGED CAVITY DETECTED at Z={cavities['plugged_z_ranges_mm']} mm! An internal bore/cup is blocked by a solid diaphragm.")
    if cavities.get("indeterminate"):
        issues.append(
            f"Cavity continuity check indeterminate ({cavities.get('failed_slices')} failed Z-slice sections)."
        )
    if cavities["enclosed_cavity_detected"]:
        warnings.append("Fully enclosed hollow cavity detected: ensure internal roof is self-supporting (<=45 deg arch) and enable 'support_on_build_plate_only'.")
    if overhangs["has_risky_internal_ceiling"]:
        warnings.append(f"Large flat internal ceiling ({overhangs['flat_internal_ceiling_area_mm2']} mm2) over cavity -- replace with <=45 deg teardrop/cone arch or sequential bridge.")
    if walls.get("critical_sub_nozzle_wall"):
        issues.append(f"Thin walls ({walls['p05_wall_mm']} mm) below {min_nozzle_w:.2f}mm ({nozzle_mm:.1f}mm nozzle) resolution -- walls will vanish in G-code!")
    elif walls.get("thin_wall_warning"):
        warnings.append(f"Thin walls detected (5th-pct={walls['p05_wall_mm']} mm < {rec_min_w:.2f}mm recommended 2-perimeter wall for {nozzle_mm:.1f}mm nozzle).")
    if cutter_zone_risk:
        if cutter_xy is not None:
            warnings.append(f"XY footprint enters {spec['display_name']} front-left {cutter_xy[0]:.0f}x{cutter_xy[1]:.0f}mm filament cutter exclusion zone.")
        else:
            warnings.append(f"XY footprint enters {spec['display_name']} left 0..{aux_strip_x:.1f}mm main-nozzle-only strip (shift X >= {aux_strip_x:.1f}mm for dual-nozzle).")
    if needs_brim:
        warnings.append(f"Small bed contact ({bed_contact_mm2:.1f} mm2) or tall aspect ratio ({slenderness:.1f}x) -- enable 5-8mm outer brim.")

    passed = len(issues) == 0

    report = {
        "file": os.path.basename(file_path),
        "path": os.path.abspath(file_path),
        "printer": printer_key,
        "printer_name": spec["display_name"],
        "dual_nozzle": bool(dual_nozzle),
        "nozzle_mm": round(float(nozzle_mm), 2),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.faces),
        "dimensions_mm": {
            "x": round(float(extents[0]), 2),
            "y": round(float(extents[1]), 2),
            "z": round(float(extents[2]), 2),
        },
        "fits_p1s_bed": fits_bed,
        "fits_build_volume": fits_bed,
        "cutter_zone_risk": cutter_zone_risk,
        "is_watertight": is_watertight,
        "is_grounded_z0": is_grounded,
        "z_min_mm": round(z_min, 4),
        "bed_contact_area_mm2": round(bed_contact_mm2, 1),
        "slenderness_ratio": round(slenderness, 2),
        "needs_brim": needs_brim,
        "volume_cm3": round(volume_cm3, 2) if (is_watertight and volume_cm3 > 0) else None,
        "volume_display": f"{volume_cm3:.2f}" if (is_watertight and volume_cm3 > 0) else "N/A (non-manifold)",
        "surface_area_cm2": round(surface_area_cm2, 2),
        "euler_number": topo["euler_number"],
        "topology": topo,
        "cavities": cavities,
        "overhangs": overhangs,
        "walls": walls,
        "wall_thickness": walls,  # alias for decision engine compatibility
        "issues": issues,
        "warnings": warnings,
        "passed": passed,
    }
    return report, mesh


def print_dfm_report(report: dict) -> None:
    print("\n================ DFM & CAVITY PRINTABILITY REPORT ================")
    print(f"File:           {report['file']} ({report['faces']} faces)")
    d = report["dimensions_mm"]
    print(f"Dimensions:     {d['x']} x {d['y']} x {d['z']} mm (Fits {report.get('printer_name', 'P1S')}: {'YES' if report['fits_p1s_bed'] else 'NO!'})")
    print(f"Watertight:     {'YES' if report['is_watertight'] else 'NO (NON-MANIFOLD)'} | Shells: {report['topology']['shell_count']} | Through-Holes (Genus): {report['topology']['through_holes_genus']}")
    z_str = "YES" if report["is_grounded_z0"] else f"NO (Zmin={report['z_min_mm']}mm)"
    print(f"Z=0 Grounded:   {z_str} | Bed Contact: {report['bed_contact_area_mm2']} mm2 | Brim: {'RECOMMENDED' if report['needs_brim'] else 'No'}")
    cav = report["cavities"]
    print(f"Cavities:       Hollow={'YES' if cav['has_internal_cavity'] else 'No'} | OpenCup={'YES' if cav['is_open_top_container'] else 'No'} | Plugged={'CRITICAL YES!' if cav['plugged_cavity_detected'] else 'Clean'}")
    ovh = report["overhangs"]
    print(f"Overhangs >45:  Total={ovh['overhang_45_area_mm2']} mm2 (External={ovh['external_overhang_area_mm2']} mm2, Steep>65={ovh['steep_overhang_65_area_mm2']} mm2, Internal={ovh['internal_ceiling_area_mm2']} mm2)")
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


def main() -> None:
    parser = argparse.ArgumentParser(description="DFM & Cavity Printability Validator for Bambu Lab P1S / X2D")
    parser.add_argument("model", help="Path to STL / 3MF / OBJ file")
    parser.add_argument("--printer", choices=["p1s", "x2d"], default=None, help="Target printer ('p1s' or 'x2d', default from .env)")
    parser.add_argument("--dual-nozzle", action="store_true", help="Validate against X2D dual-nozzle common print zone (235.5x256x256 mm)")
    parser.add_argument("--nozzle", type=float, choices=[0.2, 0.4, 0.6, 0.8], default=0.4, help="Nozzle diameter in mm (0.2, 0.4, 0.6, or 0.8)")
    parser.add_argument("--allow-multi-shell", action="store_true", help="Permit shell_count > 1 for intentional paired/multi-part exports")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    try:
        report, _ = run_dfm_audit(
            args.model,
            nozzle_mm=args.nozzle,
            printer=args.printer,
            dual_nozzle=args.dual_nozzle,
            allow_multi_shell=args.allow_multi_shell,
        )
    except Exception as exc:
        print(f"[X] DFM audit error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_dfm_report(report)
    sys.exit(0 if report["passed"] else 2)


if __name__ == "__main__":
    main()
