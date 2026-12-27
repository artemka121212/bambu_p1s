# DeepLee & ELEGOO Filament Field Guide (Bambu Lab P1S)

Research-backed and empirically tuned reference for **DeepLee** and **ELEGOO** filaments on **Bambu Lab P1S** with a **Textured PEI Plate**.

---

## 1. Brand & OEM Relationship

- **DeepLee** is a budget sub-brand / sister-factory line closely tied to **ELEGOO**. Community testing and print trials show **DeepLee Rapid PETG** and **ELEGOO Rapid PETG** behave as OEM-identical formulations (`1.27 g/cm³`, identical flow/thermal curves), as do **DeepLee Rapid PLA+** and **ELEGOO Rapid PLA+**.
- **Cardboard Spools & Enclosed AMS Warning:** Both brands predominantly ship on cardboard spools (`±0.02 mm` dimensional consistency, neat winding, no Bambu RFID tags). Inside an enclosed AMS, bare cardboard edges shed paper dust and can slip on rubber rollers — **always snap printed plastic rim adapter rings onto cardboard spools** (or respool onto reusable Bambu spools).

---

## 2. Complete Filament Matrix & P1S Profiles

| Filament | Profile Key | Nozzle (`°C`) | Bed PEI (`°C`) | Max Flow (`P1S`) | Flow / PA (`0.4 mm`) | Cooling (Part / Aux) | Drying (`°C / h`) | Best Applications |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **DeepLee / ELEGOO Rapid PETG (Black)** | `petg_rapid_bs29` / `deeplee_petg_rapid` | `240` (`0.4`) / `230→235` (`0.6`) | `75` | `18–20 mm³/s` | `0.96` (`0.945` on `0.6`) / `K0.036` | `25–50%` (`0.6`: `35–65%`) / **`0%` Aux** | `65 °C / 6–8 h` | Everyday brackets, mounts, enclosures, Gridfinity, clips, warm-room functional parts (`HDT ~66–72 °C`, `~41 MPa` tensile). |
| **DeepLee / ELEGOO Rapid PETG (White)** | `deeplee_petg_rapid_white` | `235` | `75` | `20 mm³/s` | `0.95` / `K0.036` | `25–50%` / **`0%` Aux** | `65 °C / 6–8 h` | Satin-white cosmetic organizers, housings, bathroom/kitchen trays (`classic` walls, `crosshatch 8%`, `1.0 mm` retract to eliminate white pigment wisps). |
| **ELEGOO PETG Pro** | `elegoo_petg_pro` | `240→245` | `75` | `18 mm³/s` | `0.96` / `K0.036` | `25–50%` / **`0%` Aux** | `65 °C / 6–8 h` | Detailed functional prints, low-stringing housings, watertight containers (marginally cleaner stringing than Rapid PETG at slightly lower max flow). |
| **DeepLee / ELEGOO Rapid PLA+** | `deeplee_pla_plus_rapid` / `deeplee_pla_plus` | `220` | `60` | `21 mm³/s` | `0.98` / `K0.022` | `100%` / `50%` Aux *(crack door)* | `50 °C / 4 h` | High-speed prototypes, tough indoor organizers, jigs, and zero-gap **breakaway support interface for PETG** (`--dual`). |
| **ELEGOO / DeepLee PLA Matte** | `elegoo_pla_matte` | `215→210` | `60` | **`15 mm³/s`** | `0.98` / `K0.022` | `100%` / `50%` Aux *(crack door)* | **`45–50 °C / 4–6 h`** | Architectural models, display sculptures, lampshades, non-reflective decor (hides layer lines; **never** exceed `15 mm³/s` or use for hot/high-stress parts — chalk fillers lower impact strength & `HDT ~50–55 °C`). |
| **ELEGOO ASA / ABS** | `elegoo_asa_abs` | `260→265` | `100` | `16–18 mm³/s` | `0.95` / `K0.028` | `10–35%` / **`0%` Aux** | `65 °C / 6–8 h` | Outdoor UV-exposed parts (ASA), car interiors, hot-environment mounts (`HDT ~95–100 °C`). Pre-soak `100 °C` bed 15–20 min with doors closed, add outer brim, and vent chamber after print. |
| **ELEGOO / DeepLee TPU 95A** | `elegoo_tpu_95a` | `230` | `45` | `3.6 mm³/s` | `0.98` / `PA off` | `60–100%` / **`0%` Aux** | `55 °C / 6 h` | Gaskets, vibration feet, phone cases, flexible bumpers. **NEVER put in AMS** — feed from rear external spool holder directly to the Direct Drive extruder. |

---

## 3. Practical Rules That Prevent 90% of Failures

1. **Dry Before Fast Printing:** Both Rapid PETG and PETG Pro absorb moisture fast even fresh from vacuum bags. Wet PETG pops, strings, and loses layer weld strength — dry at `65 °C` for `6–8 h`.
2. **Never Dry PLA Above `50 °C`:** PLA/PLA+/Matte softens around `55 °C` and welds into a solid brick on the spool.
3. **Pigment Matters (White vs Black):** White PETG (`TiO₂` pigment) oozes and ripples more readily than carbon-black PETG — drop temp by `5 °C` (`235 °C`), trim flow (`0.95`), bump retraction to `1.0 mm @ 45 mm/s`, and use `classic` walls (`deeplee_petg_rapid_white`).
4. **Textured PEI Cool-Down (`< 40 °C`):** Always print PETG on **Textured PEI** (never bare smooth glass/PEI without release agent) and let the plate cool below `40 °C` so large parts self-release cleanly without warping.
