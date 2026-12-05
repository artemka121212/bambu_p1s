# Bambu Lab P1S Dimensional Fits, Fasteners & FDM Thread Reference

Empirical tolerances calibrated for **Bambu Lab P1S (`0.4 mm` & `0.6 mm` nozzles, Arachne wall generator, Textured PEI, `xy_hole_compensation = 0`, `xy_contour_compensation = 0`)**.

## 1. Assembly Clearances (Radial Gap per Side)

| Fit Type | PLA / PLA+ (Radial) | Calibrated Black PETG-HF (Radial) | Typical Use Case |
| :--- | :--- | :--- | :--- |
| **Loose / Free Rotation** | `0.30 - 0.35 mm` | `0.30 - 0.35 mm` | Free slip-on lids, non-precision pins |
| **Smooth Sliding Rail / Drawer** | `0.20 - 0.22 mm` | **`0.30 mm`** (`0.08 mm` on self-centering `42°` V-ski) | Drawer runners, sliding V-rail cradles |
| **Horizontal Teardrop Hinge Pin** | `0.15 mm` | **`0.16 mm`** (`Ø5.20 mm` pin in `Ø5.52 mm` teardrop bore) | Zero-slop printable knuckles |
| **Snug / Snap-Fit Locator** | `0.12 - 0.15 mm` | **`0.15 mm`** | Snap-in glazing beads (`37°` wedge), alignment pins |
| **Locking Butterfly Dovetail Key** | `0.06 - 0.08 mm` | **`0.08 mm`** (`+0.06 mm` base lead-in; `0.04 mm` tight test coupon) | Zero-play structural panel seams (`0.4 mm` nozzle) |
| **Permanent Press Fit** | `0.05 - 0.10 mm` | `0.08 - 0.12 mm` | Bearings (`608`), permanent dowels |

## 2. Vertical Cylindrical Hole Shrinkage Compensation

Small vertical holes (`< 15 mm`) shrink inward due to polygon chord approximation and melt surface tension. Use `compensated_hole_radius(nominal_d, fit, material)` in [cad_core.py](..\..\..\..\scripts\cad_core.py):

| Metric Screw | Free Pass-Through (CAD Ø) | Direct Self-Tap in Plastic (CAD Ø) | Hex Nut Across-Flats Pocket (CAD) |
| :--- | :--- | :--- | :--- |
| **M2** | `2.35 mm` | `1.80 mm` | `4.15 mm` |
| **M2.5** | `2.85 mm` | `2.28 mm` | `5.15 mm` |
| **M3** | `3.35 - 3.40 mm` | `2.78 - 2.82 mm` | `5.68 mm` |
| **M4** | `4.40 mm` | `3.75 mm` | `7.20 mm` |
| **M5** | `5.40 mm` | `4.72 mm` | `8.22 mm` |
| **M6** | `6.45 mm` | `5.70 mm` | `10.25 mm` |

## 3. Brass Heat-Set Inserts (CNC Kitchen / Ruthex Standard)

Use `make_heat_set_insert_cutter("M3")` from [cad_core.py](..\..\..\..\scripts\cad_core.py):

| Thread | Main Bore Ø | Top Lead-In Ø (`0.8 mm` deep) | Pocket Depth (+`1.2 mm` melt relief) | Min Outer Boss Ø |
| :--- | :--- | :--- | :--- | :--- |
| **M2** | `3.2 mm` | `3.5 mm` | `4.0 mm` | `6.4 mm` |
| **M2.5** | `3.6 mm` | `3.9 mm` | `5.0 mm` | `7.0 mm` |
| **M3** | `4.0 mm` | `4.4 mm` | `5.8 mm` | `8.0 mm` |
| **M4** | `5.6 mm` | `6.0 mm` | `7.5 mm` | `10.0 mm` |
| **M5** | `6.4 mm` | `6.9 mm` | `9.0 mm` | `12.0 mm` |

## 4. Embedded Neodymium Magnets (Press-In or Mid-Print Pause)

- **Diameter clearance**: `+0.18 mm` (`e.g., 6.18 mm` CAD bore for `6x3 mm` magnet).
- **Depth clearance (enclosed mid-print pause)**: `+0.24 mm` (`3.24 mm` cavity height) + minimum `0.60 mm` (`3` layers at `0.20 mm`) top bridge roof. Ensure nozzle is **stainless steel** (or glue after print if using magnetic hardened steel assembly!).

## 5. 3D-Printed Screw Threads (Containers, Caps & Tubes)

- **Avoid standard fine ISO 60° threads (`pitch < 1.5 mm`)**: `60°` included angle creates a `60°` overhang from vertical (`30°` from horizontal), causing rough stringing in PETG.
- **Preferred FDM Thread Profile**:
  - **Flank Angle**: **`45°` from vertical** (`90°` included trapezoidal thread) — prints 100% cleanly at high speed with zero overhang curl.
  - **Pitch**: `2.0 - 3.2 mm` (`e.g., M15 x 3.2` for heavy-duty `0.6 mm` nozzle clamps; `2.0 - 3.0 mm` for `0.4 mm` containers `Ø 20 - 70 mm`).
  - **Crest/Root Truncation**: flatten sharp thread tips by `0.3 - 0.4 mm` so Arachne lays a clean perimeter loop.
  - **Radial Thread Clearance**: `0.22 - 0.28 mm` (`0.4 mm` nozzle) or **`0.30 mm`** (`0.6 mm` nozzle heavy clamp screws).
  - **Lead-In Chamfer**: always trim/chamfer the start and end of the helix so the thread never starts as a paper-thin knife edge on `Z = 0`.
