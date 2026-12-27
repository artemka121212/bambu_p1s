"""
Slicer Decision Engine & Intent Analyzer for Bambu Lab P1S
----------------------------------------------------------
Translates user intent + DFM geometry diagnostics (cavities, walls, overhangs,
slenderness) into physically tuned slicing parameters for Bambu Lab P1S
(0.2 / 0.4 / 0.6 / 0.8 mm nozzles).
"""

from __future__ import annotations

import re
import trimesh

ENGINEERING_MODES = {
    "AESTHETIC_HQ": {
        "title": "Aesthetic High Quality (Figurines, reliefs, smooth domes)",
        "pla_layer_height": "0.08",
        "petg_layer_height": "0.12",  # Avoid 0.08 mm on PETG (nozzle drag/wisps)
        "wall_loops": 3,
        "wall_generator": "arachne",
        "precise_outer_wall": 1,
        "reduce_crossing_wall": 1,
        "top_shell_layers": 6,
        "bottom_shell_layers": 5,
        "sparse_infill_density": "15%",
        "sparse_infill_pattern": "gyroid",
        "outer_wall_speed": "60",
        "inner_wall_speed": "120",
        "bridge_speed": "25",
        "elefant_foot_compensation": "0.08",
        "support_type": "tree(auto)",
        "support_style": "tree_slim",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.16",
        "support_threshold_angle": 45,
        "rationale": "Minimal stair-stepping on domes, 60 mm/s outer wall for low VFA, Arachne for fine detail.",
    },
    "MECHANICAL_STRENGTH": {
        "title": "Mechanical Strength (Brackets, levers, enclosures, structural loads)",
        "pla_layer_height": "0.20",
        "petg_layer_height": "0.20",
        "wall_loops": 5,
        "wall_generator": "arachne",
        "precise_outer_wall": 1,
        "reduce_crossing_wall": 1,
        "top_shell_layers": 4,
        "bottom_shell_layers": 4,
        "sparse_infill_density": "30%",
        "sparse_infill_pattern": "gyroid",
        "outer_wall_speed": "140",
        "inner_wall_speed": "220",
        "bridge_speed": "25",
        "elefant_foot_compensation": "0.08",
        "support_type": "tree(auto)",
        "support_style": "tree_hybrid",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.20",
        "support_threshold_angle": 50,
        "rationale": "Peak interlayer strength at 0.20 mm, 5 wall loops carry bending load, 30% non-crossing Gyroid.",
    },
    "PRECISION_FIT": {
        "title": "Precision Tolerance & Cavities (Threads, dovetails, snap-fits, hollow tubes)",
        "pla_layer_height": "0.16",
        "petg_layer_height": "0.16",
        "wall_loops": 4,
        "wall_generator": "arachne",
        "precise_outer_wall": 1,
        "reduce_crossing_wall": 1,
        "top_shell_layers": 5,
        "bottom_shell_layers": 5,
        "sparse_infill_density": "20%",
        "sparse_infill_pattern": "gyroid",
        "outer_wall_speed": "110",
        "inner_wall_speed": "190",
        "bridge_speed": "25",
        "elefant_foot_compensation": "0.08",
        "support_type": "tree(auto)",
        "support_style": "tree_hybrid",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.20",
        "support_threshold_angle": 45,
        "rationale": "Accurate mating clearances and 45-deg threads at 0.16 mm with calibrated elephant-foot compensation.",
    },
    "FAST_DRAFT": {
        "title": "Fast Prototype / Draft (Quick fit and form verification)",
        "pla_layer_height": "0.24",
        "petg_layer_height": "0.24",
        "wall_loops": 2,
        "wall_generator": "arachne",
        "precise_outer_wall": 0,
        "reduce_crossing_wall": 1,
        "top_shell_layers": 3,
        "bottom_shell_layers": 3,
        "sparse_infill_density": "15%",
        "sparse_infill_pattern": "crosshatch",
        "outer_wall_speed": "180",
        "inner_wall_speed": "240",
        "bridge_speed": "28",
        "elefant_foot_compensation": "0.10",
        "support_type": "tree(auto)",
        "support_style": "tree_slim",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.24",
        "support_threshold_angle": 45,
        "rationale": "Fast fit-check using non-crossing Crosshatch infill safe for high CoreXY speeds.",
    },
}


def _has_word(text: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if re.search(pat, text, flags=re.IGNORECASE):
            return True
    return False


def analyze_user_prompt(prompt_text: str) -> tuple[str, str, list[str]]:
    """
    Infers engineering mode and calibrated filament preset from natural language prompt.
    Uses word boundaries so 'plate'/'planar'/'plastic' never misclassify as PLA,
    and '0.08 mm clearance' / 'K0.024' never misclassify layer heights.
    """
    text = (prompt_text or "").lower()
    questions: list[str] = []

    mat_key = None
    if _has_word(text, [r"\bwhite\s+(?:rapid\s+)?petg\b", r"\bpetg\s+rapid\s+white\b", r"бел\w*\s+(?:рапид\s+)?petg", r"бел\w*\s+(?:рапид\s+)?петг"]):
        mat_key = "deeplee_petg_rapid_white"
    elif _has_word(text, [r"\bpetg\s+rapid\b", r"\bpetg_rapid_bs29\b", r"дипли\s+петг", r"петг\s+рапид", r"elegoo\s+rapid\s+petg"]):
        mat_key = "petg_rapid_black_bs29_v2"
    elif _has_word(text, [r"\bpetg[\s\-]hf\b", r"\bblack\s+petg\b", r"ч[её]рн\w*\s+(?:petg|петг)"]):
        mat_key = "black_petg_hf_calibrated"
    elif _has_word(text, [r"\bbambu\s+petg\b", r"бамбу\s+петг", r"\bpetg\s+basic\b"]):
        mat_key = "bambu_petg_basic"
    elif _has_word(text, [r"\bpetg\s+pro\b", r"\belegoo\s+petg\s+pro\b", r"петг\s+про"]):
        mat_key = "elegoo_petg_pro"
    elif _has_word(text, [r"\basa\b", r"\babs\b", r"\belegoo\s+(?:asa|abs)\b"]):
        mat_key = "elegoo_asa_abs"
    elif _has_word(text, [r"\btpu\b", r"\bflex\b", r"тпу", r"гибк"]):
        mat_key = "elegoo_tpu_95a"
    elif _has_word(text, [r"\bpetg\b", r"\bпетг\b"]):
        mat_key = "petg_rapid_black_bs29_v2"
    elif _has_word(text, [r"\bpla\s+matte\b", r"\bmatte\s+pla\b", r"\belegoo\s+pla\s+matte\b", r"матов\w*\s+(?:pla|пла)"]):
        mat_key = "elegoo_pla_matte"
    elif _has_word(text, [r"\brapid\s+pla\+?", r"\bdeeplee\s+rapid\s+pla", r"рапид\s+пла"]):
        mat_key = "deeplee_pla_plus_rapid"
    elif _has_word(text, [r"\bdeeplee\s+pla\b", r"дипли\s+пла", r"\bpla\+", r"пла\+"]):
        mat_key = "deeplee_pla_plus"
    elif _has_word(text, [r"\bbambu\s+pla\b", r"бамбу\s+пла", r"\bpla\s+basic\b"]):
        mat_key = "bambu_pla_basic"
    elif _has_word(text, [r"(?<![a-zа-яё])pla(?![a-zа-яё])", r"(?<![a-zа-яё])пла(?![a-zа-яё])"]):
        mat_key = "deeplee_pla_plus"

    mode_key = None
    if _has_word(text, [
        r"(?:layer|слой|высота\s+слоя)\s*[:=]?\s*0[.,]08\b",
        r"\b0[.,]08\s*mm\s+layer\b",
        r"фигурк", r"статуэт", r"миниатюр", r"детальн", r"гладк", r"\bhq\b", r"\bhigh\s+quality\b", r"\baesthetic\b",
    ]):
        mode_key = "AESTHETIC_HQ"
    elif _has_word(text, [
        r"резьб", r"болт", r"гайк", r"посадк", r"подшипник", r"защ[её]лк",
        r"полост", r"стакан", r"футляр", r"тубус", r"крышк", r"шпонк", r"рельс",
        r"\bthread", r"\btolerance\b", r"\bdovetail\b", r"\bclearance\b", r"\bsnap[\-\s]fit\b", r"\bprecision\b",
    ]):
        mode_key = "PRECISION_FIT"
    elif _has_word(text, [
        r"прочн", r"силов", r"нагрузк", r"креп[её]ж", r"кронштейн", r"рычаг",
        r"корпус", r"механическ", r"струбцин", r"\bbracket\b", r"\bmechanical\b", r"\bstructural\b",
    ]):
        mode_key = "MECHANICAL_STRENGTH"
    elif _has_word(text, [
        r"(?:layer|слой|высота\s+слоя)\s*[:=]?\s*0[.,]24\b",
        r"\b0[.,]24\s*mm\s+layer\b",
        r"быстр", r"чернов", r"драфт", r"\bdraft\b", r"прототип", r"\bprototype\b",
    ]):
        mode_key = "FAST_DRAFT"

    return mode_key or "MECHANICAL_STRENGTH", mat_key or "petg_rapid_black_bs29_v2", questions


def resolve_slicing_parameters(
    mode_key: str,
    material_key: str,
    model_mesh: trimesh.Trimesh = None,
    dfm_report: dict = None,
    nozzle_mm: float = 0.4,
) -> dict:
    """Returns verified slicing parameters adapted to mode, material, nozzle (0.2/0.4/0.6/0.8 mm), and DFM report."""
    mode = ENGINEERING_MODES[mode_key]
    is_petg = "petg" in str(material_key).lower()
    nz = float(nozzle_mm)
    is_02 = abs(nz - 0.2) < 0.05
    is_06 = abs(nz - 0.6) < 0.05
    is_08 = abs(nz - 0.8) < 0.05

    # Nozzle-aware AND mode-aware baseline layer heights, shells, speeds, and support Z gaps
    if is_02:
        layer_height = "0.08" if (mode_key == "AESTHETIC_HQ" and not is_petg) else ("0.12" if mode_key == "FAST_DRAFT" else "0.10")
        init_layer = "0.10"
        top_shells = 8 if mode_key == "AESTHETIC_HQ" else 7
        bottom_shells = 5
        outer_wall_speed = "40" if mode_key == "AESTHETIC_HQ" else "50"
        inner_wall_speed = "70" if mode_key == "AESTHETIC_HQ" else "80"
        elefant_foot = "0.10"
        support_top_z = "0.12"
    elif is_06:
        layer_height = "0.18" if mode_key in ("AESTHETIC_HQ", "PRECISION_FIT") else ("0.30" if mode_key == "FAST_DRAFT" else "0.24")
        init_layer = "0.30"
        top_shells = 5 if mode_key == "AESTHETIC_HQ" else 4
        bottom_shells = 4 if mode_key == "PRECISION_FIT" else 3
        outer_wall_speed = "50" if is_petg else ("70" if mode_key == "AESTHETIC_HQ" else "90")
        inner_wall_speed = "145" if is_petg else "180"
        elefant_foot = "0.15"
        support_top_z = f"{max(0.24, round(float(layer_height), 2)):.2f}"
    elif is_08:
        layer_height = "0.24" if mode_key in ("AESTHETIC_HQ", "PRECISION_FIT") else ("0.40" if mode_key == "FAST_DRAFT" else "0.32")
        init_layer = "0.40"
        top_shells = 4
        bottom_shells = 3
        outer_wall_speed = "50" if mode_key == "AESTHETIC_HQ" else "60"
        inner_wall_speed = "80"
        elefant_foot = "0.15"
        support_top_z = f"{max(0.28, round(float(layer_height), 2)):.2f}"
    else:
        layer_height = mode["petg_layer_height"] if is_petg else mode["pla_layer_height"]
        init_layer = "0.16" if float(layer_height) <= 0.10 else "0.20"
        top_shells = mode["top_shell_layers"]
        bottom_shells = mode["bottom_shell_layers"]
        outer_wall_speed = mode["outer_wall_speed"]
        inner_wall_speed = mode["inner_wall_speed"]
        elefant_foot = mode.get("elefant_foot_compensation", "0.08")
        support_top_z = mode.get("support_top_z_distance", "0.20")

    adaptive_notes: list[str] = []
    wall_loops = int(mode["wall_loops"])
    infill_pct = mode["sparse_infill_density"]
    bridge_speed = mode.get("bridge_speed", "25")

    if model_mesh is not None:
        extents = model_mesh.extents
        if max(extents) < 30.0 and not (is_06 or is_08):
            wall_loops = max(wall_loops, 4)
            adaptive_notes.append("Small footprint (<30 mm): wall loops raised to >=4.")
        if extents[0] > 160.0 or extents[1] > 160.0:
            adaptive_notes.append("Large bed footprint (>160 mm): let Textured PEI cool <40 C before removal.")

    # Smart Support & Cavity Protection from DFM Audit (safe .get() everywhere)
    enable_support = 0
    support_build_plate_only = 0
    brim_type = "no_brim"
    brim_width = "0"

    if dfm_report is not None:
        ovh = dfm_report.get("overhangs") or {}
        cav = dfm_report.get("cavities") or {}
        wt = dfm_report.get("wall_thickness") or {}

        ext_ovh_area = float(ovh.get("external_overhang_area_mm2", 0.0))
        int_ceil_area = float(ovh.get("internal_ceiling_area_mm2", 0.0))

        if ovh.get("needs_external_supports", False):
            enable_support = 1
            adaptive_notes.append(f"External overhangs ({ext_ovh_area:.1f} mm2): tree supports enabled.")
        else:
            adaptive_notes.append("Self-supporting external geometry: supports disabled.")

        if cav.get("has_internal_cavity", False) or int_ceil_area > 20.0:
            support_build_plate_only = 1
            bridge_speed = "22" if is_petg else "28"
            adaptive_notes.append("Internal cavity/ceiling detected: support_on_build_plate_only=1 enforced.")

        if wt.get("sampled") and wt.get("recommended_min_wall_mm"):
            p05 = float(wt.get("p05_wall_mm", 99.0))
            if p05 < float(wt["recommended_min_wall_mm"]):
                adaptive_notes.append(
                    f"Thin wall detected ({p05:.2f} mm < {wt['recommended_min_wall_mm']} mm recommended for {nz:.1f} mm nozzle)."
                )

        if dfm_report.get("needs_brim", False):
            bed_area = float(dfm_report.get("bed_contact_area_mm2", 0.0))
            brim_type = "outer_only"
            brim_width = "5"
            adaptive_notes.append(f"Small bed contact ({bed_area:.1f} mm2) or tall slenderness: 5 mm outer brim enabled.")

    return {
        "mode_key": mode_key,
        "mode_title": mode["title"],
        "material_key": material_key,
        "nozzle_mm": round(nz, 2),
        "layer_height": layer_height,
        "initial_layer_height": init_layer,
        "wall_loops": wall_loops,
        "wall_generator": mode.get("wall_generator", "arachne"),
        "precise_outer_wall": mode.get("precise_outer_wall", 1),
        "reduce_crossing_wall": mode.get("reduce_crossing_wall", 1),
        "top_shells": top_shells,
        "bottom_shells": bottom_shells,
        "infill_density": infill_pct,
        "infill_pattern": mode["sparse_infill_pattern"],
        "outer_wall_speed": outer_wall_speed,
        "inner_wall_speed": inner_wall_speed,
        "bridge_speed": bridge_speed,
        "bridge_flow": "0.94" if is_petg else "1",
        "elefant_foot_compensation": elefant_foot,
        "enable_support": enable_support,
        "support_on_build_plate_only": support_build_plate_only,
        "support_type": mode["support_type"],
        "support_style": mode.get("support_style", "tree_hybrid"),
        "tree_support_wall_count": mode.get("tree_support_wall_count", 1),
        "support_top_z_distance": support_top_z,
        "support_angle": mode["support_threshold_angle"],
        "brim_type": brim_type,
        "brim_width": brim_width,
        "brim_object_gap": "0.1",
        "rationale": mode["rationale"],
        "adaptive_notes": adaptive_notes,
    }
