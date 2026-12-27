"""
2D Visual Gate & Engineering Blueprint Renderer
-----------------------------------------------
Supports Principle #1 ('2D Visual Gate First') and cavity cross-section inspection:
- Mode A (3D Model Cross-Section Blueprint): Generates a 3-panel engineering sheet using
  dfm_validator.slice_mesh_z_polygons for 100% consistency with DFM cavity analysis.
- Mode B (2D SVG Vector Gate): Splits discontinuous subpaths cleanly (zero jump lines across
  letters like 'O') and checks minimum subpath feature span against nozzle line width.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import trimesh

from dfm_validator import slice_mesh_z_polygons


def render_model_blueprint(model_path: str, output_png: str = None) -> str:
    """Renders a 3-panel 2D engineering cross-section & cavity continuity blueprint."""
    p = Path(model_path).resolve()
    tmp = None
    try:
        if p.suffix.lower() in [".step", ".stp"]:
            from build123d import export_stl, import_step

            tmp = p.with_name(f"{p.stem}_{os.getpid()}_bp_tmp.stl")
            export_stl(import_step(str(p)), str(tmp), tolerance=0.01, angular_tolerance=0.1)
            mesh = trimesh.load(str(tmp), force="mesh")
        else:
            mesh = trimesh.load(str(p), force="mesh")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)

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
    ax1.set_title(f"1. XY Cross-Section @ Z={z_mid:.1f} mm\n({ext[0]:.1f} x {ext[1]:.1f} mm)", color="#e6edf3", fontsize=10, fontweight="bold")
    ax1.set_xlabel("X (mm)", color="#aeb8c4")
    ax1.set_ylabel("Y (mm)", color="#aeb8c4")

    # Panel 2: XZ Axial Cut Section @ Y = cy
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

    # Panel 3: Z-Height Solid vs Hollow Cavity Area Continuity Curve (shared with dfm_validator.py!)
    ax3 = axes[2]
    height = z_max - z_min
    margin = min(0.4, height * 0.03)
    zs = np.linspace(z_min + margin, z_max - margin, 50) if height > 1.0 else np.array([z_mid])
    solid_a, cav_a = [], []
    for z in zs:
        try:
            sa, cav_polys = slice_mesh_z_polygons(mesh, float(z))
            solid_a.append(sa)
            cav_a.append(sum(cp.area for cp in cav_polys))
        except Exception:
            solid_a.append(0.0)
            cav_a.append(0.0)

    ax3.plot(solid_a, zs, color="#00e5be", linewidth=2.0, label="Solid Wall Area (mm2)")
    ax3.plot(cav_a, zs, color="#ffb020", linewidth=2.0, linestyle="-", label="Hollow Cavity Area (mm2)")
    ax3.fill_betweenx(zs, 0, cav_a, color="#ffb020", alpha=0.18)
    ax3.set_title("3. Z-Cavity Continuity Profile\n(Shared DFM Polygonizer)", color="#e6edf3", fontsize=10, fontweight="bold")
    ax3.set_xlabel("Cross-Section Area (mm2)", color="#aeb8c4")
    ax3.set_ylabel("Z Elevation (mm)", color="#aeb8c4")
    ax3.legend(loc="best", facecolor="#181c22", edgecolor="#2e3642", labelcolor="#e6edf3", fontsize=8)

    fig.suptitle(f"BAMBU LAB P1S -- 2D ENGINEERING & CAVITY BLUEPRINT: {p.name}", color="#ffffff", fontsize=12, fontweight="bold")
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


def render_svg_gate(
    svg_path: str,
    output_png: str = None,
    scale_mm_per_unit: float = 1.0,
    nozzle_line_width_mm: float = 0.42,
) -> str:
    """
    Renders a 2D Visual Gate preview for an analytic SVG pattern before 3D projection.
    Splits discontinuous subpaths cleanly (no spurious jump chords!) and checks real minimum
    feature width against P1S nozzle line width.
    """
    import svgpathtools

    p = Path(svg_path).resolve()
    paths, _ = svgpathtools.svg2paths(str(p))

    fig, ax = plt.subplots(figsize=(12, 4.8), dpi=150)
    fig.patch.set_facecolor("#111418")
    ax.set_facecolor("#181c22")

    all_x: list[float] = []
    all_y: list[float] = []
    sub_min_spans: list[float] = []

    for path in paths:
        if len(path) == 0:
            continue
        for sub in path.continuous_subpaths():
            seg_len = float(sub.length())
            if seg_len <= 1e-6:
                continue
            n_pts = max(24, min(600, int(seg_len * 2)))
            ts = np.linspace(0.0, 1.0, n_pts)
            pts = [sub.point(float(t)) for t in ts]
            xs = [pt.real * scale_mm_per_unit for pt in pts]
            ys = [-pt.imag * scale_mm_per_unit for pt in pts]
            all_x.extend(xs)
            all_y.extend(ys)
            sx = max(xs) - min(xs)
            sy = max(ys) - min(ys)
            span = min(sx, sy) if (sx > 1e-3 and sy > 1e-3) else max(sx, sy)
            sub_min_spans.append(span)
            color = "#ff5555" if span < nozzle_line_width_mm else "#00e5be"
            ax.plot(xs, ys, color=color, linewidth=1.8)

    w_mm = (max(all_x) - min(all_x)) if all_x else 0.0
    h_mm = (max(all_y) - min(all_y)) if all_y else 0.0
    min_feat = min(sub_min_spans) if sub_min_spans else 0.0
    res_status = "OK" if min_feat >= nozzle_line_width_mm else f"WARN < {nozzle_line_width_mm:.2f} mm!"

    ax.set_aspect("equal", adjustable="datalim")
    ax.grid(True, color="#252c36", linestyle="--", linewidth=0.6)
    ax.tick_params(colors="#aeb8c4")
    ax.set_title(
        f"2D VISUAL GATE: {p.name} | Span: {w_mm:.2f} x {h_mm:.2f} mm | Min Feature: {min_feat:.2f} mm ({res_status})",
        color="#ffffff", fontsize=10, fontweight="bold",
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


def main() -> None:
    parser = argparse.ArgumentParser(description="2D Visual Gate & Cavity Blueprint Renderer")
    parser.add_argument("input", help="Path to .svg (2D Visual Gate) or .stl/.step/.3mf (2D Section Blueprint)")
    parser.add_argument("--out", help="Output PNG path", default=None)
    parser.add_argument("--svg-scale", type=float, default=1.0, help="mm per SVG unit")
    parser.add_argument("--line-width", type=float, default=0.42, help="P1S nozzle line width (mm) for SVG check")
    args = parser.parse_args()

    try:
        ext = Path(args.input).suffix.lower()
        if ext == ".svg":
            render_svg_gate(args.input, args.out, scale_mm_per_unit=args.svg_scale, nozzle_line_width_mm=args.line_width)
        else:
            render_model_blueprint(args.input, args.out)
    except Exception as exc:
        print(f"[X] Blueprint render error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
