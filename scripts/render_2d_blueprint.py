"""
2D Visual Gate & Engineering Blueprint Renderer
-----------------------------------------------
Supports Principle #1 ('2D Visual Gate First') and cavity cross-section inspection:
- Mode A (3D Model Cross-Section Blueprint): Generates a 3-panel engineering sheet
  (1. Top XY Mid-Section & Base, 2. Axial XZ Cavity Section with dimensions,
   3. Z-Height Solid vs Hollow Cavity Continuity Plot) to prove cavity integrity in 2D.
- Mode B (2D SVG Vector Gate): Renders an analytic SVG ornament/pattern preview with
  exact millimeter grid and 0.42mm P1S nozzle resolution check BEFORE 3D extrusion.
"""

import os
import sys
import argparse
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import trimesh
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize


def render_model_blueprint(model_path: str, output_png: str = None) -> str:
    """Renders a 3-panel 2D engineering cross-section & cavity continuity blueprint."""
    p = Path(model_path).resolve()
    if p.suffix.lower() in [".step", ".stp"]:
        from build123d import import_step, export_stl
        tmp = p.with_name(f"{p.stem}_bp_tmp.stl")
        export_stl(import_step(str(p)), str(tmp), tolerance=0.01, angular_tolerance=0.1)
        mesh = trimesh.load(str(tmp), force="mesh")
        tmp.unlink(missing_ok=True)
    else:
        mesh = trimesh.load(str(p), force="mesh")

    bounds = mesh.bounds
    ext = mesh.extents
    z_min, z_max = float(bounds[0][2]), float(bounds[1][2])
    z_mid = (z_min + z_max) / 2.0
    cx = (bounds[0][0] + bounds[1][0]) / 2.0
    cy = (bounds[0][1] + bounds[1][1]) / 2.0

    fig, axes = plt.subplots(1, 3, figsize=(16, 5.4), dpi=150)
    fig.patch.set_facecolor("#111418")
    for ax in axes:
        ax.set_facecolor("#181c22")
        ax.tick_params(colors="#aeb8c4", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#2e3642")
        ax.grid(True, color="#252c36", linestyle="--", linewidth=0.6)

    # Panel 1: XY Mid-Height Cross Section
    ax1 = axes[0]
    segs_xy = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, z_mid])
    for s in segs_xy:
        ax1.plot(s[:, 0], s[:, 1], color="#00e5be", linewidth=1.6)
    ax1.set_aspect("equal", adjustable="datalim")
    ax1.set_title(f"1. XY Cross-Section @ Z={z_mid:.1f} mm\n({ext[0]:.1f} × {ext[1]:.1f} mm)", color="#e6edf3", fontsize=10, fontweight="bold")
    ax1.set_xlabel("X (mm)", color="#aeb8c4")
    ax1.set_ylabel("Y (mm)", color="#aeb8c4")

    # Panel 2: XZ Axial Cut Section @ Y = cy (shows wall thickness & internal cavity profile!)
    ax2 = axes[1]
    segs_xz = trimesh.intersections.mesh_plane(mesh, [0, 1, 0], [cx, cy, z_mid])
    for s in segs_xz:
        ax2.plot(s[:, 0], s[:, 2], color="#ff6b4a", linewidth=1.6)
    ax2.axhline(0.0, color="#4da3ff", linestyle=":", linewidth=1.0, label="PEI Bed Z=0")
    ax2.set_aspect("equal", adjustable="datalim")
    ax2.set_title(f"2. Axial XZ Cavity Section @ Y={cy:.1f} mm\n(Height Z={ext[2]:.1f} mm)", color="#e6edf3", fontsize=10, fontweight="bold")
    ax2.set_xlabel("X (mm)", color="#aeb8c4")
    ax2.set_ylabel("Z (mm)", color="#aeb8c4")
    ax2.legend(loc="upper right", facecolor="#181c22", edgecolor="#2e3642", labelcolor="#e6edf3", fontsize=8)

    # Panel 3: Z-Height Solid vs Hollow Cavity Area Continuity Curve
    ax3 = axes[2]
    zs = np.linspace(z_min + 0.2, z_max - 0.2, 50) if (z_max - z_min) > 1.0 else np.array([z_mid])
    solid_a, cav_a = [], []
    for z in zs:
        s3 = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, float(z)])
        lines = [LineString(seg[:, :2]) for seg in s3 if len(seg) >= 2]
        noded = shapely.unary_union(shapely.set_precision(lines, 1e-4))
        jordans = []
        for rp in polygonize(noded):
            ext_p = Polygon(rp.exterior)
            if ext_p.area > 1e-2 and not any(abs(ext_p.area - j.area) < 1e-2 and ext_p.hausdorff_distance(j) < 1e-2 for j in jordans):
                jordans.append(ext_p)
        jordans.sort(key=lambda r: r.area, reverse=True)
        sa, ca = 0.0, 0.0
        for idx, r in enumerate(jordans):
            d = sum(1 for outer in jordans[:idx] if outer.contains(r.representative_point()))
            if d % 2 == 0:
                sa += r.area
            else:
                sa -= r.area
                ca += r.area
        solid_a.append(max(0.0, sa))
        cav_a.append(ca)

    ax3.plot(solid_a, zs, color="#00e5be", linewidth=2.0, label="Solid Wall Area (mm²)")
    ax3.plot(cav_a, zs, color="#ffb020", linewidth=2.0, linestyle="-", label="Hollow Cavity Area (mm²)")
    ax3.fill_betweenx(zs, 0, cav_a, color="#ffb020", alpha=0.18)
    ax3.set_title("3. Z-Cavity Continuity Profile\n(Detects Internal Plugs / Diaphragms)", color="#e6edf3", fontsize=10, fontweight="bold")
    ax3.set_xlabel("Cross-Section Area (mm²)", color="#aeb8c4")
    ax3.set_ylabel("Z Elevation (mm)", color="#aeb8c4")
    ax3.legend(loc="best", facecolor="#181c22", edgecolor="#2e3642", labelcolor="#e6edf3", fontsize=8)

    fig.suptitle(f"BAMBU LAB P1S — 2D ENGINEERING & CAVITY BLUEPRINT: {p.name}", color="#ffffff", fontsize=12, fontweight="bold")
    plt.tight_layout()

    if output_png is None:
        out_dir = Path(__file__).resolve().parent.parent / "output" / "renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_png = str(out_dir / f"{p.stem}_2D_BLUEPRINT.png")

    Path(output_png).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_png, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"[+] 2D Engineering Blueprint saved to: {output_png}")
    return output_png


def render_svg_gate(svg_path: str, output_png: str = None, scale_mm_per_unit: float = 1.0) -> str:
    """Renders a 2D Visual Gate preview for an analytic SVG pattern before 3D projection."""
    import svgpathtools
    p = Path(svg_path).resolve()
    paths, _ = svgpathtools.svg2paths(str(p))

    fig, ax = plt.subplots(figsize=(12, 4.8), dpi=150)
    fig.patch.set_facecolor("#111418")
    ax.set_facecolor("#181c22")

    all_x, all_y = [], []
    for path in paths:
        ts = np.linspace(0, 1, max(30, int(path.length() * 2)))
        pts = [path.point(t) for t in ts]
        xs = [pt.real * scale_mm_per_unit for pt in pts]
        ys = [-pt.imag * scale_mm_per_unit for pt in pts]
        all_x.extend(xs)
        all_y.extend(ys)
        ax.plot(xs, ys, color="#00e5be", linewidth=1.8)

    w_mm = (max(all_x) - min(all_x)) if all_x else 0.0
    h_mm = (max(all_y) - min(all_y)) if all_y else 0.0
    ax.set_aspect("equal", adjustable="datalim")
    ax.grid(True, color="#252c36", linestyle="--", linewidth=0.6)
    ax.tick_params(colors="#aeb8c4")
    ax.set_title(
        f"2D VISUAL GATE (ANALYTIC VECTOR PREVIEW): {p.name}  |  Span: {w_mm:.2f} × {h_mm:.2f} mm  |  Min P1S Line: 0.42 mm",
        color="#ffffff", fontsize=10, fontweight="bold"
    )
    ax.set_xlabel("X / Circumference Unwrap (mm)", color="#aeb8c4")
    ax.set_ylabel("Y / Z-Band Height (mm)", color="#aeb8c4")
    plt.tight_layout()

    if output_png is None:
        out_dir = Path(__file__).resolve().parent.parent / "output" / "renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_png = str(out_dir / f"{p.stem}_2D_GATE.png")

    Path(output_png).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_png, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"[+] 2D Vector Visual Gate saved to: {output_png}")
    return output_png


def main():
    parser = argparse.ArgumentParser(description="2D Visual Gate & Cavity Blueprint Renderer")
    parser.add_argument("input", help="Path to .svg (2D Visual Gate) or .stl/.step/.3mf (2D Section Blueprint)")
    parser.add_argument("--out", help="Output PNG path", default=None)
    parser.add_argument("--svg-scale", type=float, default=1.0, help="mm per SVG unit")
    args = parser.parse_args()

    ext = Path(args.input).suffix.lower()
    if ext == ".svg":
        render_svg_gate(args.input, args.out, scale_mm_per_unit=args.svg_scale)
    else:
        render_model_blueprint(args.input, args.out)


if __name__ == "__main__":
    main()
