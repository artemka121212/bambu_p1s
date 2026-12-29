"""
Watertight Bas-Relief, Depth-Map & Optical Filament Painting Generator (Bambu Lab P1S)
------------------------------------------------------------------------------------
Converts any grayscale/RGB/depth image into a closed, single-manifold watertight STL:
- Minimal boundary-fan flat Z=0 bottom (~50% fewer faces, stays <= 245k P1S face budget!).
- True 2-tier 45-degree anti-elephant-foot base chamfer + vertical perimeter walls.
- Linear-light Beer-Lambert optical transmission model aligned with real Layer-1 thickness.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image
import trimesh

from dfm_validator import BAMBU_MAX_X, BAMBU_MAX_Y, run_dfm_audit

DEFAULT_AMS_PAINT_PALETTE = [
    {"name": "Charcoal Black", "hex": "#181818", "td_mm": 0.6},
    {"name": "Slate Blue", "hex": "#2D5A88", "td_mm": 1.8},
    {"name": "Warm Ochre", "hex": "#D9822B", "td_mm": 3.0},
    {"name": "Ivory White", "hex": "#F5F5F0", "td_mm": 4.5},
]


def _hex_to_srgb01(hex_str: str) -> np.ndarray:
    raw = str(hex_str or "#808080").strip().lstrip("#")
    if len(raw) < 6:
        return np.array([0.5, 0.5, 0.5], dtype=np.float64)
    return np.array([int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)], dtype=np.float64) / 255.0


def _srgb_to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c: np.ndarray) -> np.ndarray:
    c_clamped = np.clip(c, 0.0, 1.0)
    return np.where(c_clamped <= 0.0031308, c_clamped * 12.92, 1.055 * (c_clamped ** (1.0 / 2.4)) - 0.055)


def _build_closed_heightmap_mesh(
    gz_top: np.ndarray,
    width_mm: float,
    height_mm: float,
    bed_chamfer_mm: float = 0.6,
    min_top_z: float = 1.2,
) -> trimesh.Trimesh:
    """
    Builds a closed, single-manifold watertight Trimesh from a 2D height grid (ny, nx):
    - Top surface grid (ny x nx)
    - True 45-degree perimeter chamfer ring (Z=0 inset by cham -> Z=cham full footprint -> vertical wall to Z=gz_top)
    - Minimal center-fan flat Z=0 bottom (eliminates 50% wasted bottom-grid triangles so meshes stay <= 245k faces!).
    """
    ny, nx = gz_top.shape
    xs = np.linspace(-width_mm * 0.5, width_mm * 0.5, nx)
    ys = np.linspace(-height_mm * 0.5, height_mm * 0.5, ny)
    gx, gy = np.meshgrid(xs, ys)

    cham = min(float(bed_chamfer_mm), min_top_z * 0.45, width_mm * 0.05, height_mm * 0.05)
    use_cham = cham > 0.05

    top_verts = np.column_stack([gx.ravel(), gy.ravel(), gz_top.ravel()])

    # Ordered CCW perimeter indices on the top grid (south -> east -> north -> west)
    perim_top_idx: list[int] = []
    for c in range(nx):
        perim_top_idx.append(0 * nx + c)
    for r in range(1, ny):
        perim_top_idx.append(r * nx + (nx - 1))
    for c in range(nx - 2, -1, -1):
        perim_top_idx.append((ny - 1) * nx + c)
    for r in range(ny - 2, 0, -1):
        perim_top_idx.append(r * nx + 0)

    n_perim = len(perim_top_idx)
    perim_top_arr = np.asarray(perim_top_idx, dtype=np.int64)
    p_xy = top_verts[perim_top_arr, :2]

    verts_list = [top_verts]
    faces_list = []

    # 1. Top grid faces (outward +Z)
    rr, cc = np.meshgrid(np.arange(ny - 1), np.arange(nx - 1), indexing="ij")
    t00 = rr * nx + cc
    t01 = t00 + 1
    t10 = (rr + 1) * nx + cc
    t11 = t10 + 1
    faces_list.append(np.column_stack([t00.ravel(), t01.ravel(), t11.ravel()]))
    faces_list.append(np.column_stack([t00.ravel(), t11.ravel(), t10.ravel()]))

    def _stitch_rings(upper_ring: np.ndarray, lower_ring: np.ndarray) -> None:
        nxt = np.roll(np.arange(n_perim), -1)
        u0, u1 = upper_ring, upper_ring[nxt]
        l0, l1 = lower_ring, lower_ring[nxt]
        # Outward normals for CCW perimeter looking from +Z
        faces_list.append(np.column_stack([l0, l1, u1]))
        faces_list.append(np.column_stack([l0, u1, u0]))

    curr_offset = len(top_verts)
    upper_ring = perim_top_arr

    if use_cham:
        # Vertical wall down to Z = cham
        mid_verts = np.column_stack([p_xy[:, 0], p_xy[:, 1], np.full(n_perim, cham, dtype=np.float64)])
        mid_ring = np.arange(curr_offset, curr_offset + n_perim, dtype=np.int64)
        verts_list.append(mid_verts)
        curr_offset += n_perim
        _stitch_rings(upper_ring, mid_ring)
        upper_ring = mid_ring

        # True 45-degree chamfer inset ring at Z = 0
        hx = width_mm * 0.5
        hy = height_mm * 0.5
        scale_x = (hx - cham) / max(hx, 1e-6)
        scale_y = (hy - cham) / max(hy, 1e-6)
        bot_xy = np.column_stack([p_xy[:, 0] * scale_x, p_xy[:, 1] * scale_y])
    else:
        bot_xy = p_xy

    bot_verts = np.column_stack([bot_xy[:, 0], bot_xy[:, 1], np.zeros(n_perim, dtype=np.float64)])
    bot_ring = np.arange(curr_offset, curr_offset + n_perim, dtype=np.int64)
    verts_list.append(bot_verts)
    curr_offset += n_perim
    _stitch_rings(upper_ring, bot_ring)

    # Minimal center-fan flat bottom at Z = 0 (only n_perim faces instead of 2*nx*ny!)
    center_idx = curr_offset
    verts_list.append(np.array([[0.0, 0.0, 0.0]], dtype=np.float64))
    nxt = np.roll(np.arange(n_perim), -1)
    # Downward normal (-Z) requires CW order when viewed from +Z: (center, bot_ring[nxt], bot_ring)
    faces_list.append(np.column_stack([np.full(n_perim, center_idx, dtype=np.int64), bot_ring[nxt], bot_ring]))

    mesh = trimesh.Trimesh(vertices=np.vstack(verts_list), faces=np.vstack(faces_list), process=True)
    if mesh.is_watertight and mesh.volume < 0:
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
    max_grid: int = 340,
    bed_chamfer_mm: float = 0.6,
    nozzle_mm: float = 0.4,
) -> dict:
    """Generates a closed manifold relief slab (<= 245k faces, true 45-deg bed chamfer) from a 2D image."""
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")

    im = Image.open(src).convert("L")
    w_px, h_px = im.size
    aspect = h_px / max(w_px, 1)
    height_mm = width_mm * aspect
    if width_mm > BAMBU_MAX_X or height_mm > BAMBU_MAX_Y:
        raise ValueError(
            f"Relief footprint ({width_mm:.1f}x{height_mm:.1f} mm) exceeds P1S {BAMBU_MAX_X:.0f}x{BAMBU_MAX_Y:.0f} mm bed."
        )

    if output_stl is None:
        output_stl = str(src.with_name(f"{src.stem}_relief.stl"))
    out_p = Path(output_stl).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    # Cap grid automatically so total triangles stay <= 245,000 (2*nx*ny + ~5*(nx+ny))
    eff_max = min(int(max_grid), 345)
    if w_px >= h_px:
        nx = min(eff_max, max(16, w_px))
        ny = max(16, int(round(nx * aspect)))
    else:
        ny = min(eff_max, max(16, h_px))
        nx = max(16, int(round(ny / max(aspect, 1e-6))))

    im_res = im.resize((nx, ny), Image.Resampling.LANCZOS)
    arr = np.asarray(im_res, dtype=np.float64) / 255.0
    if invert_lithophane:
        arr = 1.0 - arr
    arr = np.flipud(arr)

    gz_top = base_mm + arr * amplitude_mm
    mesh = _build_closed_heightmap_mesh(gz_top, width_mm, height_mm, bed_chamfer_mm, min_top_z=base_mm)
    mesh.export(str(out_p))

    dfm_report, _ = run_dfm_audit(str(out_p), nozzle_mm=nozzle_mm)
    return {
        "output_stl": str(out_p),
        "grid": [nx, ny],
        "faces": len(mesh.faces),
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
    Linear-light Beer-Lambert Transmission Distance (TD) optical filament painting generator.
    Synchronizes Layer-1 height with bambu_project_builder.py (0.16 mm initial layer for 0.08 mm prints)
    so Z-swap heights match real sliced layers exactly!
    """
    if abs(float(nozzle_mm) - 0.6) < 0.05 and float(layer_height_mm) < 0.12:
        raise ValueError("Layer height < 0.12 mm is unsupported on 0.6 mm nozzle; use 0.4 mm nozzle for 0.08 mm painting.")
    if "petg" in str(material_name).lower() and float(layer_height_mm) < 0.12:
        raise ValueError("0.08 mm layer height is forbidden on PETG (hardware rule); use PLA or >= 0.12 mm.")

    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")

    im = Image.open(src).convert("RGB")
    w_px, h_px = im.size
    aspect = h_px / max(w_px, 1)
    height_mm = width_mm * aspect
    if width_mm > BAMBU_MAX_X or height_mm > BAMBU_MAX_Y:
        raise ValueError(
            f"Painting footprint ({width_mm:.1f}x{height_mm:.1f} mm) exceeds P1S {BAMBU_MAX_X:.0f}x{BAMBU_MAX_Y:.0f} mm bed."
        )

    if output_stl is None:
        output_stl = str(src.with_name(f"{src.stem}_ams_painting.stl"))
    out_p = Path(output_stl).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    pal = list(palette or DEFAULT_AMS_PAINT_PALETTE)
    if len(pal) < 2 or len(pal) > 4:
        raise ValueError("AMS painting palette must contain between 2 and 4 filaments.")

    def _lum(item):
        c = _hex_to_srgb01(item["hex"])
        return float(0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])

    pal_sorted = sorted(pal, key=_lum)
    n_fil = len(pal_sorted)
    pal_lin = [_srgb_to_linear(_hex_to_srgb01(f["hex"])) for f in pal_sorted]
    pal_tds = [max(0.2, float(f.get("td_mm", 2.0))) for f in pal_sorted]

    eff_max = min(int(max_grid), 340)
    if w_px >= h_px:
        nx = min(eff_max, max(24, w_px))
        ny = max(24, int(round(nx * aspect)))
    else:
        ny = min(eff_max, max(24, h_px))
        nx = max(24, int(round(ny / max(aspect, 1e-6))))

    im_res = im.resize((nx, ny), Image.Resampling.LANCZOS)
    img_srgb = np.asarray(im_res, dtype=np.float64) / 255.0
    img_lin_flipped = _srgb_to_linear(np.flipud(img_srgb))

    # Match bambu_project_builder.py Layer-1 height (0.16 mm when lh <= 0.10, else 0.20 mm)
    lh = float(layer_height_mm)
    init_lh = 0.16 if lh <= 0.10 else 0.20

    def _layer_to_z(layer_num: int) -> float:
        if layer_num <= 1:
            return init_lh
        return round(init_lh + (layer_num - 1) * lh, 3)

    if int(total_layers) < int(base_layers) + n_fil:
        raise ValueError(f"total_layers ({total_layers}) must be >= base_layers + palette_size ({base_layers + n_fil}).")

    usable_layers = int(total_layers) - int(base_layers)
    total_l = int(total_layers)
    swap_layers: list[int] = []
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

    # Linear-light Beer-Lambert optical simulation: TD = thickness where transmission drops to 1% (k = ln(100) / TD)
    ln100 = math.log(100.0)
    k_levels = np.arange(base_layers, total_l + 1, dtype=np.int32)
    sim_lin = []
    for k in k_levels:
        curr = pal_lin[0].copy()
        for lyr in range(1, int(k) + 1):
            fi = _filament_for_layer(lyr)
            thick = init_lh if lyr == 1 else lh
            alpha = 1.0 - math.exp(-ln100 * thick / pal_tds[fi])
            curr = curr * (1.0 - alpha) + pal_lin[fi] * alpha
        sim_lin.append(curr)
    sim_lin_arr = np.asarray(sim_lin, dtype=np.float64)

    flat_img = img_lin_flipped.reshape(-1, 1, 3)
    diff = flat_img - sim_lin_arr.reshape(1, -1, 3)
    weights = np.array([2.0, 4.0, 3.0], dtype=np.float64).reshape(1, 1, 3)
    err = np.sum(weights * (diff ** 2), axis=2)
    best_idx = np.argmin(err, axis=1)
    best_k = k_levels[best_idx].reshape(ny, nx)
    gz_top = np.where(best_k <= 1, init_lh, init_lh + (best_k - 1) * lh)

    mesh = _build_closed_heightmap_mesh(
        gz_top, width_mm, height_mm, bed_chamfer_mm, min_top_z=_layer_to_z(base_layers)
    )
    mesh.export(str(out_p))

    sim_srgb = _linear_to_srgb(sim_lin_arr[best_idx].reshape(ny, nx, 3))
    sim_img = (np.flipud(sim_srgb) * 255.0).clip(0, 255).astype(np.uint8)
    orig_u8 = (img_srgb * 255.0).clip(0, 255).astype(np.uint8)
    gap = np.full((ny, 8, 3), 32, dtype=np.uint8)
    preview_path = out_p.with_name(f"{out_p.stem}_PAINTING_PREVIEW.png")
    Image.fromarray(np.hstack([orig_u8, gap, sim_img]), mode="RGB").save(preview_path)

    swaps_meta = [
        {
            "layer": sw_lyr,
            "z_mm": _layer_to_z(sw_lyr),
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
        "faces": len(mesh.faces),
        "dimensions_mm": dfm_report["dimensions_mm"],
        "layer_height_mm": lh,
        "initial_layer_height_mm": init_lh,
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
            quality=f"{lh:.2f}",
            enable_auto_orient=False,
            supports_policy="off",
            color_swaps=swap_tuples,
            palette_colors=pal_colors,
            ams_eco=True,
        )
        result["project_3mf"] = slicer_res["project_3mf"]
        result["slice_verification"] = slicer_res["slice_verification"]

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Watertight Bas-Relief, Lithophane & AMS Filament Painting Generator")
    parser.add_argument("image", help="Input grayscale/RGB/depth image path")
    parser.add_argument("--out", default=None, help="Output .stl path")
    parser.add_argument("--width", type=float, default=100.0, help="Target X width in mm")
    parser.add_argument("--base", type=float, default=1.68, help="Solid backing thickness in mm (relief mode)")
    parser.add_argument("--amp", type=float, default=2.4, help="Relief height amplitude in mm (relief mode)")
    parser.add_argument("--lithophane", action="store_true", help="Invert dark/light for backlit lithophanes")
    parser.add_argument("--ams-painting", action="store_true", help="Enable Beer-Lambert TD multi-color AMS painting")
    parser.add_argument("--layer-height", type=float, default=0.08, help="Layer height (mm) for --ams-painting")
    parser.add_argument("--base-layers", type=int, default=8, help="Opaque base layers for --ams-painting")
    parser.add_argument("--total-layers", type=int, default=28, help="Total optical layers for --ams-painting")
    parser.add_argument("--palette-json", default=None, help="Optional JSON file with 2..4 [{name,hex,td_mm}] filaments")
    parser.add_argument("--build-3mf", default=None, help="Optional .3mf path to slice & package immediately (--ams-painting)")
    parser.add_argument("--material", default="bambu_pla_basic", help="Filament preset for --build-3mf")
    parser.add_argument("--max-grid", type=int, default=340, help="Max grid samples along longest edge (capped <=345 for <=245k faces)")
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
            max_grid=min(args.max_grid, 340),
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
    if not res["dfm_passed"]:
        sys.exit(2)
    if args.ams_painting and args.build_3mf:
        sv = res.get("slice_verification") or {}
        if not sv.get("verified", False):
            sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
