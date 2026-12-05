"""
Reverse Engineering Toolkit (ArUco Photo Calibration -> Metric Blueprint -> Silhouette Gauge)
---------------------------------------------------------------------------------------------
Workflow for recreating broken brackets, mounts, gaskets, and enclosures from photos + calipers:
1. calibration-sheet: Generates an A4 (210 x 297 mm) printable 1:1 PDF mat with 4 corner
   DICT_4X4_50 ArUco markers at exact known coordinates + metric scale grid.
2. rectify: Detects the 4 ArUco markers (or uses 2-point caliper pixel coordinates) to
   remove perspective distortion via cv2.findHomography and outputs an exact 10 px/mm
   orthographic blueprint PNG with millimeter grid for analytic build123d modeling.
3. silhouette-gauge: Extrudes a fast 3-layer (0.60 mm) physical test template from any
   .step / .stl / .3mf cross-section so fit can be checked on the real object in ~3 minutes.
"""

import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np


ARUCO_DICT_TYPE = cv2.aruco.DICT_4X4_50
A4_W_MM = 210.0
A4_H_MM = 297.0
MARKER_SIZE_MM = 24.0
# Centers of ArUco IDs 0 (TL), 1 (TR), 2 (BR), 3 (BL) in mm on A4 sheet
MARKER_CENTERS_MM = {
    0: (24.0, 24.0),
    1: (A4_W_MM - 24.0, 24.0),
    2: (A4_W_MM - 24.0, A4_H_MM - 24.0),
    3: (24.0, A4_H_MM - 24.0),
}


def generate_aruco_calibration_sheet(output_pdf: str, output_png: str = None) -> dict:
    """Generates a 1:1 A4 PDF calibration mat (plus PNG preview) with 4 ArUco markers."""
    from fpdf import FPDF

    out_pdf = Path(output_pdf).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if output_png is None:
        out_png = str(out_pdf.with_suffix(".png"))
    out_png_p = Path(output_png).resolve()
    out_png_p.parent.mkdir(parents=True, exist_ok=True)

    px_per_mm = 10.0  # ~254 DPI crisp raster mat
    w_px = int(round(A4_W_MM * px_per_mm))
    h_px = int(round(A4_H_MM * px_per_mm))
    canvas = np.full((h_px, w_px, 3), 255, dtype=np.uint8)

    # Light 10 mm metric grid inside usable work area
    x0, y0 = int(42 * px_per_mm), int(42 * px_per_mm)
    x1, y1 = int((A4_W_MM - 42) * px_per_mm), int((A4_H_MM - 42) * px_per_mm)
    for mm_x in range(40, int(A4_W_MM - 40) + 1, 10):
        px = int(mm_x * px_per_mm)
        col = (205, 215, 225) if mm_x % 50 != 0 else (160, 175, 190)
        cv2.line(canvas, (px, y0), (px, y1), col, 1 if mm_x % 50 != 0 else 2)
    for mm_y in range(40, int(A4_H_MM - 40) + 1, 10):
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
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (40, 40, 40), 2, cv2.LINE_AA
        )

    # 100 mm verification bar at top
    bar_x0 = int(55 * px_per_mm)
    bar_x1 = int(155 * px_per_mm)
    bar_y = int(20 * px_per_mm)
    cv2.line(canvas, (bar_x0, bar_y), (bar_x1, bar_y), (0, 0, 0), 4)
    cv2.line(canvas, (bar_x0, bar_y - 12), (bar_x0, bar_y + 12), (0, 0, 0), 3)
    cv2.line(canvas, (bar_x1, bar_y - 12), (bar_x1, bar_y + 12), (0, 0, 0), 3)
    cv2.putText(
        canvas, "100.0 mm SCALE CHECK (PRINT AT 100% / NO SCALING)",
        (bar_x0, bar_y - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (20, 20, 20), 2, cv2.LINE_AA
    )

    cv2.imwrite(str(out_png_p), canvas)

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
    """Returns exact [TL, TR, BR, BL] corner coordinates in mm for each ArUco marker ID."""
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
    Rectifies a photo placed on the A4 ArUco mat (4 markers IDs 0..3) into an exact
    millimeter-calibrated orthographic PNG (10 px/mm default), OR scales a flat photo
    via a known 2-point caliper distance (--caliper-px x1,y1,x2,y2 --caliper-mm <val>).
    """
    src_path = Path(image_path).resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"Input image not found: {src_path}")

    img = cv2.imread(str(src_path))
    if img is None:
        raise ValueError(f"Could not read image: {src_path}")

    if output_png is None:
        out_dir = Path(__file__).resolve().parent.parent / "output" / "renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_png = str(out_dir / f"{src_path.stem}_RECTIFIED_BLUEPRINT.png")
    out_p = Path(output_png).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    aruco_dict = cv2.aruco.getPredefinedDictionary(ARUCO_DICT_TYPE)
    params = cv2.aruco.DetectorParameters()
    detector = cv2.aruco.ArucoDetector(aruco_dict, params)
    corners, ids, _ = detector.detectMarkers(img)

    detected_ids = []
    mode_used = "aruco_homography"
    if ids is not None and len(ids) >= 4:
        world_corners = _aruco_corner_world_points_mm()
        src_pts, dst_pts = [], []
        for c, mid_arr in zip(corners, ids.flatten()):
            mid = int(mid_arr)
            if mid in world_corners:
                detected_ids.append(mid)
                src_pts.append(c[0])  # 4 corners: TL, TR, BR, BL
                dst_pts.append(world_corners[mid] * px_per_mm)
        if len(set(detected_ids)) == 4:
            src_arr = np.vstack(src_pts).astype(np.float32)
            dst_arr = np.vstack(dst_pts).astype(np.float32)
            H, _ = cv2.findHomography(src_arr, dst_arr, method=cv2.RANSAC)
            out_w = int(round(A4_W_MM * px_per_mm))
            out_h = int(round(A4_H_MM * px_per_mm))
            rectified = cv2.warpPerspective(img, H, (out_w, out_h), flags=cv2.INTER_CUBIC)
        else:
            raise RuntimeError(f"Detected ArUco IDs {detected_ids}, need all 4 IDs [0, 1, 2, 3] for homography.")
    elif caliper_px is not None and caliper_mm is not None and caliper_mm > 0:
        mode_used = "caliper_scale"
        x1, y1, x2, y2 = caliper_px
        pix_dist = math.hypot(x2 - x1, y2 - y1)
        if pix_dist < 1.0:
            raise ValueError("Caliper pixel span is too small.")
        scale = (caliper_mm * px_per_mm) / pix_dist
        out_w = max(100, int(round(img.shape[1] * scale)))
        out_h = max(100, int(round(img.shape[0] * scale)))
        rectified = cv2.resize(img, (out_w, out_h), interpolation=cv2.INTER_CUBIC)
    else:
        found = ids.flatten().tolist() if ids is not None else []
        raise RuntimeError(
            f"Could not detect all 4 ArUco markers (found={found}) and no --caliper-px/--caliper-mm fallback given."
        )

    # Overlay subtle 10 mm / 50 mm metric grid for visual inspection
    annotated = rectified.copy()
    step10 = int(round(10.0 * px_per_mm))
    step50 = int(round(50.0 * px_per_mm))
    h_r, w_r = annotated.shape[:2]
    for x in range(0, w_r, step10):
        thick = 2 if (x % step50 == 0) else 1
        col = (0, 180, 255) if (x % step50 == 0) else (80, 140, 160)
        cv2.line(annotated, (x, 0), (x, h_r), col, thick)
        if x % step50 == 0 and x > 0:
            cv2.putText(annotated, f"{x/px_per_mm:.0f}mm", (x + 4, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2)
    for y in range(0, h_r, step10):
        thick = 2 if (y % step50 == 0) else 1
        col = (0, 180, 255) if (y % step50 == 0) else (80, 140, 160)
        cv2.line(annotated, (0, y), (w_r, y), col, thick)
        if y % step50 == 0 and y > 0:
            cv2.putText(annotated, f"{y/px_per_mm:.0f}mm", (6, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2)

    cv2.imwrite(str(out_p), annotated)
    return {
        "mode": mode_used,
        "detected_aruco_ids": sorted(set(detected_ids)),
        "px_per_mm": px_per_mm,
        "output_png": str(out_p),
        "rectified_size_px": [w_r, h_r],
        "rectified_size_mm": [round(w_r / px_per_mm, 2), round(h_r / px_per_mm, 2)],
    }


def make_silhouette_gauge(
    model_path: str,
    output_stl: str = None,
    slice_z_mm: float = 2.0,
    gauge_thickness_mm: float = 0.60,
) -> dict:
    """
    Extrudes a 0.60 mm (3-layer) physical silhouette fit-check gauge from a model's
    horizontal cross-section at slice_z_mm so tolerances can be physically tested in 3 minutes.
    """
    import trimesh
    import shapely
    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize
    from build123d import Align, BuildPart, Face, Wire, extrude, export_stl, import_step

    p = Path(model_path).resolve()
    if p.suffix.lower() in [".step", ".stp"]:
        tmp = p.with_name(f"{p.stem}_gauge_tmp.stl")
        export_stl(import_step(str(p)), str(tmp), tolerance=0.01, angular_tolerance=0.08)
        mesh = trimesh.load(str(tmp), force="mesh")
        tmp.unlink(missing_ok=True)
    else:
        mesh = trimesh.load(str(p), force="mesh")

    z0 = float(mesh.bounds[0][2]) + float(slice_z_mm)
    segs = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, z0])
    if len(segs) == 0:
        raise ValueError(f"No cross-section geometry at Z={z0:.2f} mm in {p.name}")

    lines = [LineString(s[:, :2]) for s in segs if len(s) >= 2]
    noded = shapely.unary_union(shapely.set_precision(lines, 1e-3))
    polys = [Polygon(rp.exterior) for rp in polygonize(noded) if rp.area > 0.5]
    polys.sort(key=lambda g: g.area, reverse=True)
    if not polys:
        raise ValueError("Could not reconstruct closed 2D polygons for silhouette gauge.")

    # Reconstruct even-odd solid region via symmetric difference
    region = polys[0]
    for poly in polys[1:]:
        region = region.symmetric_difference(poly)

    geoms = list(region.geoms) if hasattr(region, "geoms") else [region]
    solids = []
    for g in geoms:
        if g.area < 0.5:
            continue
        ext_pts = [(float(x), float(y), 0.0) for x, y in g.exterior.coords[:-1]]
        outer_w = Wire.make_polygon([tuple(pt) for pt in ext_pts])
        inner_ws = []
        for hole in g.interiors:
            h_pts = [(float(x), float(y), 0.0) for x, y in hole.coords[:-1]]
            inner_ws.append(Wire.make_polygon([tuple(pt) for pt in h_pts]))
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


def main():
    parser = argparse.ArgumentParser(description="Reverse Engineering Toolkit (ArUco -> Homography -> Silhouette Gauge)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cal = sub.add_parser("calibration-sheet", help="Generate 1:1 A4 ArUco calibration PDF & PNG")
    p_cal.add_argument("--out-pdf", default=str(Path(__file__).resolve().parent.parent / "output" / "aruco_a4_calibration_mat.pdf"))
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
    if args.cmd == "calibration-sheet":
        res = generate_aruco_calibration_sheet(args.out_pdf, args.out_png)
    elif args.cmd == "rectify":
        cpx = tuple(float(v) for v in args.caliper_px.split(",")) if args.caliper_px else None
        res = rectify_photo_to_metric_blueprint(args.image, args.out, px_per_mm=args.px_per_mm, caliper_px=cpx, caliper_mm=args.caliper_mm)
    else:
        res = make_silhouette_gauge(args.model, args.out, slice_z_mm=args.z, gauge_thickness_mm=args.thickness)

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
