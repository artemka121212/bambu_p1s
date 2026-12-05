"""
Watertight Bas-Relief, Depth-Map & Lithophane Generator (Bambu Lab P1S)
-----------------------------------------------------------------------
Converts any grayscale image or ComfyUI depth map into a 100% closed, single-manifold
watertight STL grounded at Z=0 with an optional 45-degree anti-elephant-foot base chamfer.
Validates output via dfm_validator.py automatically.
"""

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image
import trimesh

from dfm_validator import run_dfm_audit

DEFAULT_AMS_PAINT_PALETTE = [
    {"name": "Charcoal Black", "hex": "#181818", "td_mm": 0.6},
    {"name": "Slate Blue", "hex": "#2D5A88", "td_mm": 1.8},
    {"name": "Warm Ochre", "hex": "#D9822B", "td_mm": 3.0},
    {"name": "Ivory White", "hex": "#F5F5F0", "td_mm": 4.5},
]


def _hex_to_rgb01(hex_str: str) -> np.ndarray:
    raw = str(hex_str or "#808080").strip().lstrip("#")
    if len(raw) < 6:
        return np.array([0.5, 0.5, 0.5], dtype=np.float64)
    return np.array([int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)], dtype=np.float64) / 255.0


def _build_closed_heightmap_mesh(
    gz_top: np.ndarray,
    width_mm: float,
    height_mm: float,
    bed_chamfer_mm: float = 0.6,
    min_top_z: float = 1.2,
) -> trimesh.Trimesh:
    """Builds a closed, single-manifold watertight Trimesh from a 2D height grid (ny, nx)."""
    ny, nx = gz_top.shape
    xs = np.linspace(-width_mm * 0.5, width_mm * 0.5, nx)
    ys = np.linspace(-height_mm * 0.5, height_mm * 0.5, ny)
    gx, gy = np.meshgrid(xs, ys)

    cham = min(float(bed_chamfer_mm), min_top_z * 0.45, width_mm * 0.05, height_mm * 0.05)
    if cham > 0.05:
        xs_bot = np.linspace(-width_mm * 0.5 + cham, width_mm * 0.5 - cham, nx)
        ys_bot = np.linspace(-height_mm * 0.5 + cham, height_mm * 0.5 - cham, ny)
    else:
        xs_bot, ys_bot = xs, ys
    bx, by = np.meshgrid(xs_bot, ys_bot)
    bz_bot = np.zeros_like(bx)

    n_pts = ny * nx
    top_verts = np.column_stack([gx.ravel(), gy.ravel(), gz_top.ravel()])
    bot_verts = np.column_stack([bx.ravel(), by.ravel(), bz_bot.ravel()])
    verts = np.vstack([top_verts, bot_verts])

    def t_idx(r, c):
        return r * nx + c

    def b_idx(r, c):
        return n_pts + r * nx + c

    rr, cc = np.meshgrid(np.arange(ny - 1), np.arange(nx - 1), indexing="ij")
    t00 = rr * nx + cc
    t01 = t00 + 1
    t10 = (rr + 1) * nx + cc
    t11 = t10 + 1

    top_f1 = np.column_stack([t00.ravel(), t01.ravel(), t11.ravel()])
    top_f2 = np.column_stack([t00.ravel(), t11.ravel(), t10.ravel()])

    b00 = n_pts + t00
    b01 = n_pts + t01
    b10 = n_pts + t10
    b11 = n_pts + t11
    bot_f1 = np.column_stack([b00.ravel(), b11.ravel(), b01.ravel()])
    bot_f2 = np.column_stack([b00.ravel(), b10.ravel(), b11.ravel()])

    faces = [top_f1, top_f2, bot_f1, bot_f2]

    c_arr = np.arange(nx - 1)
    s_t0, s_t1 = t_idx(0, c_arr), t_idx(0, c_arr + 1)
    s_b0, s_b1 = b_idx(0, c_arr), b_idx(0, c_arr + 1)
    faces.extend([np.column_stack([s_b0, s_b1, s_t1]), np.column_stack([s_b0, s_t1, s_t0])])

    n_t0, n_t1 = t_idx(ny - 1, c_arr), t_idx(ny - 1, c_arr + 1)
    n_b0, n_b1 = b_idx(ny - 1, c_arr), b_idx(ny - 1, c_arr + 1)
    faces.extend([np.column_stack([n_t0, n_t1, n_b1]), np.column_stack([n_t0, n_b1, n_b0])])

    r_arr = np.arange(ny - 1)
    w_t0, w_t1 = t_idx(r_arr, 0), t_idx(r_arr + 1, 0)
    w_b0, w_b1 = b_idx(r_arr, 0), b_idx(r_arr + 1, 0)
    faces.extend([np.column_stack([w_t0, w_t1, w_b1]), np.column_stack([w_t0, w_b1, w_b0])])

    e_t0, e_t1 = t_idx(r_arr, nx - 1), t_idx(r_arr + 1, nx - 1)
    e_b0, e_b1 = b_idx(r_arr, nx - 1), b_idx(r_arr + 1, nx - 1)
    faces.extend([np.column_stack([e_b0, e_b1, e_t1]), np.column_stack([e_b0, e_t1, e_t0])])

    mesh = trimesh.Trimesh(vertices=verts, faces=np.vstack(faces), process=True)
    if mesh.volume < 0:
        mesh.invert()
    mesh.fix_normals()
    return mesh


def heightmap_to_printable_relief(
    image_path: str,
    output_stl: str = None,
    width_mm: float = 100.0,
    base_mm: float = 1.68,
    amplitude_mm: float = 2.4,
    invert_lithophane: bool = False,
    max_grid: int = 380,
    bed_chamfer_mm: float = 0.6,
    nozzle_mm: float = 0.4,
) -> dict:
    """
    Generates a closed manifold relief slab from a 2D image/depth map:
    - Top surface (nx x ny grid) displaced along +Z in [base_mm .. base_mm + amplitude_mm]
    - Bottom flat plane at Z = 0.0 mm (inward chamfered by bed_chamfer_mm when > 0)
    - Closed perimeter side skirts with consistent outward triangle winding.
    """
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")

    if output_stl is None:
        output_stl = str(src.with_name(f"{src.stem}_relief.stl"))
    out_p = Path(output_stl).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    im = Image.open(src).convert("L")
    w_px, h_px = im.size
    aspect = h_px / max(w_px, 1)

    if w_px >= h_px:
        nx = min(max_grid, max(16, w_px))
        ny = max(16, int(round(nx * aspect)))
    else:
        ny = min(max_grid, max(16, h_px))
        nx = max(16, int(round(ny / max(aspect, 1e-6))))

    im_res = im.resize((nx, ny), Image.Resampling.LANCZOS)
    arr = np.asarray(im_res, dtype=np.float64) / 255.0
    if invert_lithophane:
        arr = 1.0 - arr
    # Flip Y so top of image corresponds to +Y on bed
    arr = np.flipud(arr)

    height_mm = width_mm * aspect
    gz_top = base_mm + arr * amplitude_mm
    mesh = _build_closed_heightmap_mesh(gz_top, width_mm, height_mm, bed_chamfer_mm, min_top_z=base_mm)
    mesh.export(str(out_p))

    dfm_report, _ = run_dfm_audit(str(out_p), nozzle_mm=nozzle_mm)
    return {
        "output_stl": str(out_p),
        "grid": [nx, ny],
        "dimensions_mm": dfm_report["dimensions_mm"],
        "invert_lithophane": invert_lithophane,
        "dfm_passed": dfm_report["passed"],
        "is_watertight": dfm_report["is_watertight"],
        "dfm_report": dfm_report,
    }


def image_to_ams_filament_painting(
    image_path: str,
    output_stl: str = None,
    width_mm: float = 120.0,
    layer_height_mm: float = 0.08,
    base_layers: int = 8,
    total_layers: int = 28,
    max_grid: int = 320,
    palette: list[dict] = None,
    bed_chamfer_mm: float = 0.4,
    nozzle_mm: float = 0.4,
    build_3mf_path: str = None,
    material_name: str = "bambu_pla_basic",
) -> dict:
    """
    HueForge-style Beer-Lambert Transmission Distance (TD) optical filament painting generator.
    Maps a 2D RGB image into discrete layer heights so 2..4 AMS filaments produce continuous
    gradients with only (N-1) layer-triggered AMS swaps and minimal waste.
    """
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")

    if output_stl is None:
        output_stl = str(src.with_name(f"{src.stem}_ams_painting.stl"))
    out_p = Path(output_stl).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    pal = list(palette or DEFAULT_AMS_PAINT_PALETTE)
    if len(pal) < 2 or len(pal) > 4:
        raise ValueError("AMS painting palette must contain between 2 and 4 filaments.")

    # Sort filaments dark -> light by perceptual luminance
    def _lum(item):
        c = _hex_to_rgb01(item["hex"])
        return float(0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])

    pal_sorted = sorted(pal, key=_lum)
    n_fil = len(pal_sorted)
    pal_rgbs = [_hex_to_rgb01(f["hex"]) for f in pal_sorted]
    pal_tds = [max(0.2, float(f.get("td_mm", 2.0))) for f in pal_sorted]

    im = Image.open(src).convert("RGB")
    w_px, h_px = im.size
    aspect = h_px / max(w_px, 1)
    if w_px >= h_px:
        nx = min(max_grid, max(24, w_px))
        ny = max(24, int(round(nx * aspect)))
    else:
        ny = min(max_grid, max(24, h_px))
        nx = max(24, int(round(ny / max(aspect, 1e-6))))

    im_res = im.resize((nx, ny), Image.Resampling.LANCZOS)
    img_rgb = np.asarray(im_res, dtype=np.float64) / 255.0
    img_rgb_flipped = np.flipud(img_rgb)

    # Distribute swap layer indices evenly across [base_layers + 2 .. total_layers - 3]
    usable_layers = max(n_fil * 3, int(total_layers) - int(base_layers))
    total_l = int(base_layers) + usable_layers
    swap_layers = []
    for s_idx in range(1, n_fil):
        lyr = int(round(base_layers + (s_idx / n_fil) * usable_layers))
        lyr = max(base_layers + 1, min(total_l - 1, lyr))
        if swap_layers and lyr <= swap_layers[-1]:
            lyr = swap_layers[-1] + 1
        swap_layers.append(lyr)

    def _filament_for_layer(layer_idx: int) -> int:
        f_idx = 0
        for s_idx, sw_lyr in enumerate(swap_layers):
            if layer_idx >= sw_lyr:
                f_idx = s_idx + 1
        return f_idx

    # Forward Beer-Lambert optical simulation for every discrete height k in [base_layers .. total_l]
    k_levels = np.arange(base_layers, total_l + 1, dtype=np.int32)
    sim_rgbs = []
    for k in k_levels:
        curr = pal_rgbs[0].copy()
        for lyr in range(1, int(k) + 1):
            fi = _filament_for_layer(lyr)
            f_rgb = pal_rgbs[fi]
            td = pal_tds[fi]
            alpha = 1.0 - math.exp(-float(layer_height_mm) / max(td * 0.35, 0.05))
            curr = curr * (1.0 - alpha) + f_rgb * alpha
        sim_rgbs.append(curr)
    sim_rgbs_arr = np.asarray(sim_rgbs, dtype=np.float64)  # (K, 3)

    # Vectorized perceptual RGB match: 2*dR^2 + 4*dG^2 + 3*dB^2
    flat_img = img_rgb_flipped.reshape(-1, 1, 3)  # (N, 1, 3)
    diff = flat_img - sim_rgbs_arr.reshape(1, -1, 3)
    weights = np.array([2.0, 4.0, 3.0], dtype=np.float64).reshape(1, 1, 3)
    err = np.sum(weights * (diff ** 2), axis=2)
    best_idx = np.argmin(err, axis=1)
    best_k = k_levels[best_idx].reshape(ny, nx)
    gz_top = best_k.astype(np.float64) * float(layer_height_mm)

    height_mm = width_mm * aspect
    mesh = _build_closed_heightmap_mesh(
        gz_top, width_mm, height_mm, bed_chamfer_mm, min_top_z=float(base_layers * layer_height_mm)
    )
    mesh.export(str(out_p))

    # Save side-by-side optical preview PNG (Original vs Simulated AMS Print)
    sim_img = (np.flipud(sim_rgbs_arr[best_idx].reshape(ny, nx, 3)) * 255.0).clip(0, 255).astype(np.uint8)
    orig_u8 = (img_rgb * 255.0).clip(0, 255).astype(np.uint8)
    gap = np.full((ny, 8, 3), 32, dtype=np.uint8)
    side_by_side = np.hstack([orig_u8, gap, sim_img])
    preview_path = out_p.with_name(f"{out_p.stem}_PAINTING_PREVIEW.png")
    Image.fromarray(side_by_side, mode="RGB").save(preview_path)

    swaps_meta = [
        {
            "layer": sw_lyr,
            "z_mm": round(sw_lyr * float(layer_height_mm), 2),
            "extruder": idx + 2,
            "filament": pal_sorted[idx + 1]["name"],
            "hex": pal_sorted[idx + 1]["hex"],
        }
        for idx, sw_lyr in enumerate(swap_layers)
    ]

    dfm_report, _ = run_dfm_audit(str(out_p), nozzle_mm=nozzle_mm)
    result = {
        "output_stl": str(out_p),
        "preview_png": str(preview_path),
        "grid": [nx, ny],
        "dimensions_mm": dfm_report["dimensions_mm"],
        "layer_height_mm": layer_height_mm,
        "base_layers": base_layers,
        "total_layers": total_l,
        "palette": pal_sorted,
        "color_swaps": swaps_meta,
        "dfm_passed": dfm_report["passed"],
        "is_watertight": dfm_report["is_watertight"],
        "dfm_report": dfm_report,
    }

    if build_3mf_path:
        from bambu_project_builder import build_bambu_project
        swap_tuples = [(s["z_mm"], s["extruder"]) for s in swaps_meta]
        pal_colors = [p["hex"] for p in pal_sorted]
        slicer_res = build_bambu_project(
            input_files=[str(out_p)],
            output_filename=build_3mf_path,
            material_name=material_name,
            nozzle_mm=nozzle_mm,
            mode="aesthetic",
            quality=f"{layer_height_mm:.2f}",
            enable_auto_orient=False,
            supports_policy="off",
            color_swaps=swap_tuples,
            palette_colors=pal_colors,
            ams_eco=True,
        )
        result["project_3mf"] = slicer_res["project_3mf"]
        result["slice_verification"] = slicer_res["slice_verification"]

    return result


def main():
    parser = argparse.ArgumentParser(description="Watertight Bas-Relief, Lithophane & AMS Filament Painting Generator")
    parser.add_argument("image", help="Input grayscale/RGB/depth image path")
    parser.add_argument("--out", default=None, help="Output .stl path")
    parser.add_argument("--width", type=float, default=100.0, help="Target X width in mm")
    parser.add_argument("--base", type=float, default=1.68, help="Solid backing thickness in mm (relief mode)")
    parser.add_argument("--amp", type=float, default=2.4, help="Relief height amplitude in mm (relief mode)")
    parser.add_argument("--lithophane", action="store_true", help="Invert dark/light for backlit lithophanes")
    parser.add_argument("--ams-painting", action="store_true", help="Enable HueForge-style Beer-Lambert TD multi-color AMS painting")
    parser.add_argument("--layer-height", type=float, default=0.08, help="Layer height (mm) for --ams-painting")
    parser.add_argument("--base-layers", type=int, default=8, help="Opaque base layers for --ams-painting")
    parser.add_argument("--total-layers", type=int, default=28, help="Total optical layers for --ams-painting")
    parser.add_argument("--palette-json", default=None, help="Optional JSON file with 2..4 [{name,hex,td_mm}] filaments")
    parser.add_argument("--build-3mf", default=None, help="Optional .3mf path to slice & package immediately (--ams-painting)")
    parser.add_argument("--material", default="bambu_pla_basic", help="Filament preset for --build-3mf")
    parser.add_argument("--max-grid", type=int, default=380, help="Max grid samples along longest edge")
    parser.add_argument("--chamfer", type=float, default=0.6, help="Bottom Z=0 45-deg chamfer (mm)")
    parser.add_argument("--nozzle", type=float, choices=[0.4, 0.6], default=0.4)
    args = parser.parse_args()

    if args.ams_painting:
        pal = json.loads(Path(args.palette_json).read_text(encoding="utf-8")) if args.palette_json else None
        res = image_to_ams_filament_painting(
            image_path=args.image,
            output_stl=args.out,
            width_mm=args.width,
            layer_height_mm=args.layer_height,
            base_layers=args.base_layers,
            total_layers=args.total_layers,
            max_grid=min(args.max_grid, 320),
            palette=pal,
            bed_chamfer_mm=min(args.chamfer, 0.4),
            nozzle_mm=args.nozzle,
            build_3mf_path=args.build_3mf,
            material_name=args.material,
        )
    else:
        res = heightmap_to_printable_relief(
            image_path=args.image,
            output_stl=args.out,
            width_mm=args.width,
            base_mm=args.base,
            amplitude_mm=args.amp,
            invert_lithophane=args.lithophane,
            max_grid=args.max_grid,
            bed_chamfer_mm=args.chamfer,
            nozzle_mm=args.nozzle,
        )
    print(json.dumps({k: v for k, v in res.items() if k != "dfm_report"}, indent=2, ensure_ascii=False))
    sys.exit(0 if res["dfm_passed"] else 2)


if __name__ == "__main__":
    main()
