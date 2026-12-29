"""
Reverse Engineering Toolkit (ArUco Photo Calibration -> Metric Blueprint -> Silhouette Gauge)
---------------------------------------------------------------------------------------------
Unicode/Cyrillic-safe OpenCV I/O, homography reprojection verification, clean caliper fallback,
deduplicated silhouette gauge reconstruction, and try/finally temp cleanup.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

import cv2
import numpy as np

ARUCO_DICT_TYPE = cv2.aruco.DICT_4X4_50
A4_W_MM = 210.0
A4_H_MM = 297.0
MARKER_SIZE_MM = 24.0
MARKER_CENTERS_MM = {
    0: (24.0, 24.0),
    1: (A4_W_MM - 24.0, 24.0),
    2: (A4_W_MM - 24.0, A4_H_MM - 24.0),
    3: (24.0, A4_H_MM - 24.0),
}


def _imread_unicode(path: Path) -> np.ndarray | None:
    """Windows Cyrillic/Unicode-safe image reader (avoids cv2.imread CP1251/UTF-8 mojibake)."""
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _imwrite_unicode(path: Path, img: np.ndarray) -> None:
    """Windows Cyrillic/Unicode-safe image writer (avoids cv2.imwrite mojibake & checks return value)."""
    ext = path.suffix.lower() or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise RuntimeError(f"Failed to encode image as '{ext}' for {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buf.tobytes())


def generate_aruco_calibration_sheet(output_pdf: str, output_png: str = None) -> dict:
    """Generates a 1:1 A4 PDF calibration mat (plus PNG preview) with 4 ArUco markers."""
    from fpdf import FPDF

    out_pdf = Path(output_pdf).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    out_png_p = Path(output_png).resolve() if output_png else out_pdf.with_suffix(".png")

    px_per_mm = 10.0
    w_px = int(round(A4_W_MM * px_per_mm))
    h_px = int(round(A4_H_MM * px_per_mm))
    canvas = np.full((h_px, w_px, 3), 255, dtype=np.uint8)

    # Light 10 mm metric grid strictly inside usable work area [42..168] x [42..255]
    x0, y0 = int(42 * px_per_mm), int(42 * px_per_mm)
    x1, y1 = int((A4_W_MM - 42) * px_per_mm), int((A4_H_MM - 42) * px_per_mm)
    for mm_x in range(50, int(A4_W_MM - 42) + 1, 10):
        px = int(mm_x * px_per_mm)
        col = (205, 215, 225) if mm_x % 50 != 0 else (160, 175, 190)
        cv2.line(canvas, (px, y0), (px, y1), col, 1 if mm_x % 50 != 0 else 2)
    for mm_y in range(50, int(A4_H_MM - 42) + 1, 10):
        py = int(mm_y * px_per_mm)
        col = (205, 215, 225) if mm_y % 50 != 0 else (160, 175, 190)
        cv2.line(canvas, (x0, py), (x1, py), col, 1 if mm_y % 50 != 0 else 2)

    aruco_dict = cv2.aruco.getPredefinedDictionary(ARUCO_DICT_TYPE)
    m_px = int(round(MARKER_SIZE_MM * px_per_mm))
    half_m = m_px // 2

    for mid, (cx_mm, cy_mm) in MARKER_CENTERS_MM.items():
        marker = cv2.aruco.generateImageMarker(aruco_dict, mid, m_px)
        marker_rgb = cv2.cvtColor(marker, cv2.COLOR_GRAY2BGR)
        cx_px = int(round(cx_mm * px_per_mm))
        cy_px = int(round(cy_mm * px_per_mm))
        canvas[cy_px - half_m:cy_px - half_m + m_px, cx_px - half_m:cx_px - half_m + m_px] = marker_rgb
        cv2.putText(
            canvas, f"ID {mid}", (cx_px - half_m, cy_px + half_m + 24),
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (40, 40, 40), 2, cv2.LINE_AA,
        )

    bar_x0 = int(55 * px_per_mm)
    bar_x1 = int(155 * px_per_mm)
    bar_y = int(20 * px_per_mm)
    cv2.line(canvas, (bar_x0, bar_y), (bar_x1, bar_y), (0, 0, 0), 4)
    cv2.line(canvas, (bar_x0, bar_y - 12), (bar_x0, bar_y + 12), (0, 0, 0), 3)
    cv2.line(canvas, (bar_x1, bar_y - 12), (bar_x1, bar_y + 12), (0, 0, 0), 3)
    cv2.putText(
        canvas, "100.0 mm SCALE CHECK (PRINT AT 100% / NO SCALING)",
        (bar_x0, bar_y - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (20, 20, 20), 2, cv2.LINE_AA,
    )

    _imwrite_unicode(out_png_p, canvas)

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.image(str(out_png_p), x=0, y=0, w=A4_W_MM, h=A4_H_MM)
    pdf.output(str(out_pdf))

    return {
        "pdf": str(out_pdf),
        "png": str(out_png_p),
        "a4_mm": [A4_W_MM, A4_H_MM],
        "marker_size_mm": MARKER_SIZE_MM,
        "marker_centers_mm": MARKER_CENTERS_MM,
    }


def _aruco_corner_world_points_mm() -> dict[int, np.ndarray]:
    half = MARKER_SIZE_MM * 0.5
    pts = {}
    for mid, (cx, cy) in MARKER_CENTERS_MM.items():
        pts[mid] = np.array([
            [cx - half, cy - half],
            [cx + half, cy - half],
            [cx + half, cy + half],
            [cx - half, cy + half],
        ], dtype=np.float32)
    return pts


def rectify_photo_to_metric_blueprint(
    image_path: str,
    output_png: str = None,
    px_per_mm: float = 10.0,
    caliper_px: tuple[float, float, float, float] = None,
    caliper_mm: float = None,
) -> dict:
    """
    Rectifies a photo placed on the A4 ArUco mat (IDs 0..3) into a calibrated orthographic PNG,
    with clean fallback to 2-point caliper scaling and homography reprojection error validation.
    """
    if px_per_mm <= 0.1:
        raise ValueError(f"px_per_mm must be > 0.1, got {px_per_mm}")

    src_path = Path(image_path).resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"Input image not found: {src_path}")

    img = _imread_unicode(src_path)
    if img is None:
        raise ValueError(f"Could not decode image: {src_path}")

    if output_png is None:
        out_dir = Path(__file__).resolve().parent.parent / "work" / "blueprints"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_png = str(out_dir / f"{src_path.stem}_RECTIFIED_BLUEPRINT.png")
    out_p = Path(output_png).resolve()

    aruco_dict = cv2.aruco.getPredefinedDictionary(ARUCO_DICT_TYPE)
    params = cv2.aruco.DetectorParameters()
    detector = cv2.aruco.ArucoDetector(aruco_dict, params)
    corners, ids, _ = detector.detectMarkers(img)

    detected_ids: list[int] = []
    reproj_err_px: float | None = None
    mode_used = "aruco_homography"
    rectified = None

    if ids is not None and len(ids) >= 4:
        world_corners = _aruco_corner_world_points_mm()
        src_pts, dst_pts = [], []
        seen: set[int] = set()
        for c, mid_arr in zip(corners, ids.flatten()):
            mid = int(mid_arr)
            if mid in world_corners and mid not in seen:
                seen.add(mid)
                detected_ids.append(mid)
                src_pts.append(c[0])
                dst_pts.append(world_corners[mid] * px_per_mm)
        if len(seen) == 4:
            src_arr = np.vstack(src_pts).astype(np.float32)
            dst_arr = np.vstack(dst_pts).astype(np.float32)
            H, _ = cv2.findHomography(src_arr, dst_arr, method=cv2.RANSAC)
            if H is not None:
                proj = cv2.perspectiveTransform(src_arr.reshape(-1, 1, 2), H).reshape(-1, 2)
                reproj_err_px = round(float(np.mean(np.linalg.norm(proj - dst_arr, axis=1))), 3)
                out_w = int(round(A4_W_MM * px_per_mm))
                out_h = int(round(A4_H_MM * px_per_mm))
                rectified = cv2.warpPerspective(img, H, (out_w, out_h), flags=cv2.INTER_CUBIC)

    if rectified is None:
        if caliper_px is not None and caliper_mm is not None and caliper_mm > 0:
            mode_used = "caliper_scale"
            x1, y1, x2, y2 = caliper_px
            pix_dist = math.hypot(x2 - x1, y2 - y1)
            if pix_dist < 1.0:
                raise ValueError("Caliper pixel span is too small.")
            # Preserve exact isotropic aspect ratio & pixel density (never clamp W/H independently! M14)
            scale = (caliper_mm * px_per_mm) / pix_dist
            out_w = max(1, int(round(img.shape[1] * scale)))
            out_h = max(1, int(round(img.shape[0] * scale)))
            rectified = cv2.resize(img, (out_w, out_h), interpolation=cv2.INTER_CUBIC)
        else:
            found = sorted(set(int(x) for x in ids.flatten().tolist())) if ids is not None else []
            raise RuntimeError(
                f"Could not detect all 4 ArUco markers [0,1,2,3] (found={found}) and no --caliper-px/--caliper-mm fallback given."
            )

    annotated = rectified.copy()
    h_r, w_r = annotated.shape[:2]
    mm_x = 0.0
    while mm_x * px_per_mm < w_r:
        x = int(round(mm_x * px_per_mm))
        is_major = int(round(mm_x)) % 50 == 0
        cv2.line(annotated, (x, 0), (x, h_r), (0, 180, 255) if is_major else (80, 140, 160), 2 if is_major else 1)
        if is_major and x > 0:
            cv2.putText(annotated, f"{int(round(mm_x))}mm", (x + 4, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2)
        mm_x += 10.0

    mm_y = 0.0
    while mm_y * px_per_mm < h_r:
        y = int(round(mm_y * px_per_mm))
        is_major = int(round(mm_y)) % 50 == 0
        cv2.line(annotated, (0, y), (w_r, y), (0, 180, 255) if is_major else (80, 140, 160), 2 if is_major else 1)
        if is_major and y > 0:
            cv2.putText(annotated, f"{int(round(mm_y))}mm", (6, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2)
        mm_y += 10.0

    _imwrite_unicode(out_p, annotated)
    return {
        "mode": mode_used,
        "detected_aruco_ids": sorted(set(detected_ids)),
        "reprojection_error_px": reproj_err_px,
        "px_per_mm": px_per_mm,
        "output_png": str(out_p),
        "rectified_size_px": [w_r, h_r],
        "rectified_size_mm": [round(w_r / px_per_mm, 2), round(h_r / px_per_mm, 2)],
        "parallax_note": "Scale is exact on the Z=0 mat plane; verify elevated features (>5 mm tall) with digital calipers.",
    }


def make_silhouette_gauge(
    model_path: str,
    output_stl: str = None,
    slice_z_mm: float = 2.0,
    gauge_thickness_mm: float = 0.60,
) -> dict:
    """
    Extrudes a 0.60 mm (3-layer) physical silhouette fit-check gauge from a model's
    horizontal cross-section at slice_z_mm (deduplicated loops, GeometryCollection-safe, try/finally temp cleanup).
    """
    import shapely
    from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon
    from shapely.ops import polygonize
    import trimesh
    from build123d import Face, Wire, export_stl, extrude, import_step

    p = Path(model_path).resolve()
    tmp = None
    try:
        if p.suffix.lower() in [".step", ".stp"]:
            tmp = p.with_name(f"{p.stem}_{os.getpid()}_gauge_tmp.stl")
            export_stl(import_step(str(p)), str(tmp), tolerance=0.01, angular_tolerance=0.08)
            mesh = trimesh.load(str(tmp), force="mesh")
        else:
            mesh = trimesh.load(str(p), force="mesh")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)

    z0 = float(mesh.bounds[0][2]) + float(slice_z_mm)
    segs = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, z0])
    if len(segs) == 0:
        raise ValueError(f"No cross-section geometry at Z={z0:.2f} mm in {p.name}")

    lines = [LineString(s[:, :2]) for s in segs if len(s) >= 2]
    noded = shapely.unary_union(shapely.set_precision(lines, 1e-3))
    # Deduplicate exterior loops BEFORE symmetric_difference (prevents duplicate loops canceling to empty!)
    polys: list[Polygon] = []
    for rp in polygonize(noded):
        ext_p = Polygon(rp.exterior)
        if ext_p.area > 0.5:
            if not any(abs(ext_p.area - q.area) < 1e-2 and ext_p.hausdorff_distance(q) < 1e-2 for q in polys):
                polys.append(ext_p)
    polys.sort(key=lambda g: g.area, reverse=True)
    if not polys:
        raise ValueError("Could not reconstruct closed 2D polygons for silhouette gauge.")

    region = polys[0]
    for poly in polys[1:]:
        region = region.symmetric_difference(poly)

    def _collect_polys(g) -> list[Polygon]:
        if g.is_empty:
            return []
        if isinstance(g, Polygon):
            return [g]
        if isinstance(g, (MultiPolygon, GeometryCollection)):
            out = []
            for sub in g.geoms:
                out.extend(_collect_polys(sub))
            return out
        return []

    geoms = _collect_polys(region)
    solids = []
    for g in geoms:
        if g.area < 0.5:
            continue
        ext_pts = [(float(x), float(y), 0.0) for x, y in g.exterior.coords[:-1]]
        outer_w = Wire.make_polygon(ext_pts)
        inner_ws = [
            Wire.make_polygon([(float(x), float(y), 0.0) for x, y in hole.coords[:-1]])
            for hole in g.interiors
        ]
        f = Face(outer_w, inner_ws)
        solids.append(extrude(f, amount=gauge_thickness_mm))

    if not solids:
        raise RuntimeError("Failed to extrude silhouette gauge.")

    part = solids[0]
    for s in solids[1:]:
        part = part + s

    if output_stl is None:
        output_stl = str(p.with_name(f"{p.stem}_silhouette_gauge.stl"))
    out_p = Path(output_stl).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    export_stl(part, str(out_p), tolerance=0.005, angular_tolerance=0.04)

    return {
        "input": str(p),
        "output_stl": str(out_p),
        "slice_z_mm": round(z0, 2),
        "thickness_mm": gauge_thickness_mm,
        "polygon_count": len(geoms),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Reverse Engineering Toolkit (ArUco -> Homography -> Silhouette Gauge)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cal = sub.add_parser("calibration-sheet", help="Generate 1:1 A4 ArUco calibration PDF & PNG")
    p_cal.add_argument("--out-pdf", default=str(Path(__file__).resolve().parent.parent / "work" / "aruco_a4_calibration_mat.pdf"))
    p_cal.add_argument("--out-png", default=None)

    p_rec = sub.add_parser("rectify", help="Rectify photo using ArUco markers or caliper span")
    p_rec.add_argument("image", help="Input photo path")
    p_rec.add_argument("--out", default=None, help="Output metric blueprint PNG")
    p_rec.add_argument("--px-per-mm", type=float, default=10.0)
    p_rec.add_argument("--caliper-px", default=None, help="x1,y1,x2,y2 pixel coordinates of known feature")
    p_rec.add_argument("--caliper-mm", type=float, default=None, help="Measured mm span between caliper points")

    p_g = sub.add_parser("silhouette-gauge", help="Create 0.6mm physical fit-check template from CAD/STL")
    p_g.add_argument("model", help="Path to .step / .stl / .3mf")
    p_g.add_argument("--out", default=None)
    p_g.add_argument("--z", type=float, default=2.0, help="Cross-section height above Zmin (mm)")
    p_g.add_argument("--thickness", type=float, default=0.60, help="Gauge thickness (mm)")

    args = parser.parse_args()
    try:
        if args.cmd == "calibration-sheet":
            res = generate_aruco_calibration_sheet(args.out_pdf, args.out_png)
        elif args.cmd == "rectify":
            cpx = tuple(float(v) for v in args.caliper_px.split(",")) if args.caliper_px else None
            res = rectify_photo_to_metric_blueprint(args.image, args.out, px_per_mm=args.px_per_mm, caliper_px=cpx, caliper_mm=args.caliper_mm)
        else:
            res = make_silhouette_gauge(args.model, args.out, slice_z_mm=args.z, gauge_thickness_mm=args.thickness)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    except Exception as exc:
        print(f"[X] Reverse engineering error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
