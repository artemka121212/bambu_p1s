---
name: assembly-and-joinery
description: >-
  Multi-part assembly engineering, calibrated butterfly dovetail joinery, oversized part
  auto-splitting (>256 mm P1S bed), 5-minute Fit-Check Coupons, Gridfinity bins, bd_warehouse
  metric threads, and 3D B-rep collision + CoG tipping audits via scripts/assembly_core.py.
---

# Multi-Part Assembly, Joinery & Tolerance Coupon Skill

Uses [assembly_core.py](..\..\..\scripts\assembly_core.py) for multi-part mechanical designs on the Bambu Lab P1S.

## Key Capabilities

1. **Oversized Part Auto-Splitter (`split_part_with_butterfly_joints`)**:
   - Automatically splits parts larger than `256 mm` along `X` or `Y`, cuts recessed blind butterfly dovetail sockets into both halves, and outputs snug (`0.08 mm` Black PETG-HF clearance) double-ended butterfly keys with pry slots.
2. **5-Minute Fit-Check Coupons (`create_fit_check_coupon`)**:
   - Before printing large multi-hour enclosures, brackets, or threaded collars, slice a `2.4 mm` tall local coupon around the critical joint/bore (`~4 g`, `6 min` print) to physically verify tolerances.
3. **3D Collision, Air-Gap & CoG Tipping Audit (`verify_assembly`)**:
   - Checks exact B-rep pairwise boolean interference `(part_a & part_b).volume` (blocks overlaps `> 0.05 mm³`), measures `cKDTree` minimum clearance (`mm`) between moving parts, and computes the combined 3D Center of Gravity + horizontal tipping margin (`mm`) relative to the `Z = 0` ground hull.
4. **Standard Threads, Gridfinity, `openGrid` & Plate Auto-Nesting**:
   - `make_fdm_45_helical_thread(...)` for support-free `45°` trapezoidal FDM threads;
   - `make_standard_thread(...)` (`bd_warehouse.thread.IsoThread`) for standard metric profiles;
   - `make_gridfinity_bin(grid_x, grid_y, height_u, magnet_holes=True)` for native `42 mm` pitch Gridfinity storage bins;
   - `make_opengrid_tile(cols, rows, lite=False)` & `make_opengrid_snap(style="flush"|"hook")` for `28 mm` pitch `openGrid` wall boards & locking hooks;
   - `auto_nest_parts_on_plates(part_paths)` for 2D First-Fit Decreasing bed packing (`256×256 mm` with `18×28 mm` cutter-zone avoidance).
