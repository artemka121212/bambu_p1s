---
name: dfm-printability-audit
description: >-
  Deep DFM, internal cavity continuity, nozzle-aware wall thickness (0.4mm & 0.6mm),
  overhang ceiling, and manifold topology validation for Bambu Lab P1S 3D printing.
---

# DFM & Cavity Printability Audit Skill (`dfm_validator.py`)

Use this skill immediately after generating or modifying any 3D model and before packaging a `.3mf` project.

## Run Full DFM & Cavity Audit

```powershell
python scripts\dfm_validator.py "models\part.stl" --nozzle 0.4
# Or for 0.6mm nozzle structural parts:
python scripts\dfm_validator.py "models\panel.stl" --nozzle 0.6 --json
```

## What `dfm_validator.py` Verifies

1. **Z-Slice Cavity Continuity (`analyze_z_cavities`)**:
   - Slices the model across horizontal planes using `shapely` polygonization and flags `plugged_cavity_detected = True` whenever an internal bore, tube, or cup is blocked by an accidental solid diaphragm.
2. **Multi-Shell & Euler Genus Topology (`analyze_shells_and_topology`)**:
   - Evaluates $\chi = V - E + F = 2(k - g)$, blocks overlapping unmerged watertight shells (`overlapping_unmerged_shells`), and flags floating debris or trapped internal voids.
3. **External Overhangs vs Internal Ceilings (`analyze_overhangs_and_ceilings`)**:
   - Distinguishes build-plate-reachable external overhangs from internal ceilings (`> 250 mm²`) over cavities where supports would be entombed.
4. **Nozzle-Aware Wall Thickness Check (`analyze_wall_thickness`, `rtree`-accelerated)**:
   - **`0.4 mm` nozzle**: `< 0.40 mm` **CRITICAL BLOCK**, `< 0.84 mm` **WARNING** (aim for `>= 1.26 mm` = 3 perimeters).
   - **`0.6 mm` nozzle**: `< 0.60 mm` **CRITICAL BLOCK**, `< 1.24 mm` **WARNING** (aim for `>= 1.86 mm` = 3 perimeters).
5. **P1S Build Plate & `18 × 28 mm` Cutter Exclusion Zone**:
   - Verifies `256 x 256 x 250 mm` usable printable envelope (`256 mm` nominal P1S frame), `Z = 0` grounding, front-left `18 × 28 mm` filament cutter exclusion zone clearance, and slenderness ratio (`H / W > 2.8` -> `5 mm` outer brim).
