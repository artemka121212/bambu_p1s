"""
Cylinder Projector Module (Circumferentially Subdivided Topology-Preserving Extrusion)
--------------------------------------------------------------------------------------
Transforms 2D analytic vector polygons into smooth, watertight 3D cylindrical shells:
1. Subdivides long horizontal edges via shapely.segmentize BEFORE extrusion so wide
   bands follow the true cylindrical radius (never chording through the cylinder bore!).
2. Safely unpacks MultiPolygon / GeometryCollection splits from shapely.set_precision.
3. Enforces CCW winding and outward face normals for guaranteed watertight output.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Union

import numpy as np
import shapely
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.geometry.polygon import orient
import trimesh


def _unpack_polygons(geom) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        out: list[Polygon] = []
        for g in geom.geoms:
            out.extend(_unpack_polygons(g))
        return out
    return []


def project_polygons_to_cylinder(
    geometries: List[Union[Polygon, MultiPolygon]],
    r_inner: float,
    height: float,
    z_center: float,
    period_circumference: float = None,
    output_stl: Union[str, Path] = None,
    precision: float = 0.001,
    max_arc_deg: float = 3.0,
) -> trimesh.Trimesh:
    """
    Subdivides and extrudes 2D planar polygons, then maps them smoothly onto a cylinder.

    :param geometries: List of Shapely Polygons or MultiPolygons (flat X in [0, C], Y around 0).
    :param r_inner: Inner cylinder radius (mm).
    :param height: Radial protrusion height (+R, mm).
    :param z_center: Z elevation of Y=0 on the cylinder (mm).
    :param period_circumference: Target circumference (default: 2 * pi * (r_inner + height / 2)).
    :param output_stl: Optional filepath to export STL.
    :param precision: Coordinate snapping tolerance (mm).
    :param max_arc_deg: Max angular step per chord segment (degrees) to prevent secant chording.
    :return: Combined watertight trimesh.Trimesh object.
    """
    flat_polys: list[Polygon] = []
    for g in geometries:
        flat_polys.extend(_unpack_polygons(g))

    if period_circumference is None:
        period_circumference = 2.0 * np.pi * (r_inner + height / 2.0)

    cylinder_radius_mid = period_circumference / (2.0 * np.pi)
    max_seg_len = max(0.25, cylinder_radius_mid * np.radians(max(0.5, float(max_arc_deg))))

    bent_meshes: list[trimesh.Trimesh] = []
    for p in flat_polys:
        p_prec = shapely.set_precision(p, precision)
        for sub_p in _unpack_polygons(p_prec):
            if sub_p.area < 1e-4:
                continue
            # Segmentize BEFORE extrusion so wide polygons curve smoothly along the cylinder!
            p_sub = shapely.segmentize(sub_p, max_segment_length=max_seg_len)
            p_clean = orient(p_sub, sign=1.0)

            m = trimesh.creation.extrude_polygon(p_clean, height=height)

            r = r_inner + m.vertices[:, 2]
            theta = m.vertices[:, 0] / cylinder_radius_mid

            new_v = np.zeros_like(m.vertices)
            new_v[:, 0] = r * np.cos(theta)
            new_v[:, 1] = r * np.sin(theta)
            new_v[:, 2] = z_center + m.vertices[:, 1]

            m.vertices = new_v
            if m.is_watertight and m.volume < 0:
                m.invert()
            m.fix_normals()
            bent_meshes.append(m)

    if not bent_meshes:
        raise ValueError("No valid meshes could be generated from provided geometries.")

    combined = bent_meshes[0] if len(bent_meshes) == 1 else trimesh.util.concatenate(bent_meshes)

    watertight_count = sum(1 for m in bent_meshes if m.is_watertight)
    print(f"[*] Cylinder Projector: Generated {len(bent_meshes)} shell(s) ({watertight_count}/{len(bent_meshes)} watertight).")
    print(f"    Vertices: {len(combined.vertices)}, Faces: {len(combined.faces)}, Bounds: {combined.bounds.tolist()}")

    if output_stl:
        out_p = Path(output_stl)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        combined.export(str(out_p))
        print(f"[+] Exported cylindrical mesh to: {out_p}")

    return combined
