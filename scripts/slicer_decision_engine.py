"""
Slicer Decision Engine & Intent Analyzer for Bambu Lab P1S
----------------------------------------------------------
Translates user intent + DFM geometry diagnostics (cavities, walls, overhangs,
slenderness) into physically tuned slicing parameters for Bambu Lab P1S (0.4mm & 0.6mm nozzles).
"""

import trimesh

ENGINEERING_MODES = {
    "AESTHETIC_HQ": {
        "title": "Aesthetic High Quality (Миниатюры, фигурки, рельефы, максимальная гладкость)",
        "pla_layer_height": "0.08",
        "petg_layer_height": "0.12",  # PETG sweet spot avoiding nozzle drag/wisps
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
        "rationale": "Минимальная шаговость на куполах, сниженная скорость внешней стенки 60 мм/с без ряби, генератор Arachne для тонкого рельефа."
    },
    "MECHANICAL_STRENGTH": {
        "title": "Mechanical Strength (Кронштейны, рычаги, корпусы, силовые детали)",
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
        "outer_wall_speed": "160",
        "inner_wall_speed": "240",
        "bridge_speed": "25",
        "elefant_foot_compensation": "0.08",
        "support_type": "tree(auto)",
        "support_style": "tree_hybrid",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.20",
        "support_threshold_angle": 50,
        "rationale": "Пиковая межслойная прочность на слое 0.20 мм, 5 периметров держат 80% изгибающей нагрузки, 30% Gyroid без пересечений на одном слое."
    },
    "PRECISION_FIT": {
        "title": "Precision Tolerance & Cavities (Резьбы, посадки, футляры, защелки, полые тубусы)",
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
        "outer_wall_speed": "120",
        "inner_wall_speed": "200",
        "bridge_speed": "25",
        "elefant_foot_compensation": "0.08",
        "support_type": "tree(auto)",
        "support_style": "tree_hybrid",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.20",
        "support_threshold_angle": 45,
        "rationale": "Точные диаметры посадок (0.08 мм шпонки / 0.30 мм V-рельсы и 45° резьбы) на 0.16 мм, компенсация слоновьей ноги 0.08 мм (0.4 мм сопло) / 0.15 мм (0.6 мм сопло), мосты 25 мм/с."
    },
    "FAST_DRAFT": {
        "title": "Fast Prototype / Draft (Быстрая проверка габаритов и собираемости)",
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
        "bridge_speed": "30",
        "elefant_foot_compensation": "0.10",
        "support_type": "tree(auto)",
        "support_style": "tree_slim",
        "tree_support_wall_count": 1,
        "support_top_z_distance": "0.20",
        "support_threshold_angle": 45,
        "rationale": "Ускоренная проверка посадки, Crosshatch заполнение исключает удары сопла на скоростях CoreXY."
    }
}


def analyze_user_prompt(prompt_text: str):
    """Infers engineering mode and filament preset from natural language prompt."""
    text = (prompt_text or "").lower()
    questions = []

    mat_key = None
    if any(w in text for w in ["petg rapid", "дипли петг", "петг рапид"]):
        mat_key = "deeplee_petg_rapid"
    elif any(w in text for w in ["petg hf", "petg-hf", "black petg", "черный petg", "чёрный petg", "черный петг", "чёрный петг"]):
        mat_key = "black_petg_hf_calibrated"
    elif any(w in text for w in ["bambu petg", "бамбу петг", "petg basic", "петг бейсик"]):
        mat_key = "bambu_petg_basic"
    elif any(w in text for w in ["petg", "петг"]):
        mat_key = "black_petg_hf_calibrated"
    elif any(w in text for w in ["deeplee pla", "дипли пла", "pla+", "пла+"]):
        mat_key = "deeplee_pla_plus"
    elif any(w in text for w in ["bambu pla", "бамбу пла", "pla basic"]):
        mat_key = "bambu_pla_basic"
    elif any(w in text for w in ["pla", "пла"]):
        mat_key = "deeplee_pla_plus"

    mode_key = None
    if any(w in text for w in ["0.08", "0,08", "фигурк", "статуэт", "миниатюр", "детальн", "гладк", "hq", "high quality"]):
        mode_key = "AESTHETIC_HQ"
    elif any(w in text for w in ["резьб", "болт", "гайк", "посадк", "подшипник", "защелк", "полост", "стакан", "футляр", "тубус", "крышк", "шпонк", "рельс"]):
        mode_key = "PRECISION_FIT"
    elif any(w in text for w in ["прочн", "силов", "нагрузк", "крепеж", "кронштейн", "рычаг", "корпус", "механическ", "струбцин"]):
        mode_key = "MECHANICAL_STRENGTH"
    elif any(w in text for w in ["0.24", "0,24", "быстр", "чернов", "драфт", "draft", "прототип"]):
        mode_key = "FAST_DRAFT"

    return mode_key or "MECHANICAL_STRENGTH", mat_key or "black_petg_hf_calibrated", questions


def resolve_slicing_parameters(
    mode_key: str,
    material_key: str,
    model_mesh: trimesh.Trimesh = None,
    dfm_report: dict = None,
    nozzle_mm: float = 0.4
) -> dict:
    """Returns verified slicing parameters adapted to material, nozzle (0.2 / 0.4 / 0.6 / 0.8 mm), and DFM report."""
    mode = ENGINEERING_MODES[mode_key]
    is_petg = "petg" in material_key.lower()
    nz = float(nozzle_mm)
    is_02 = abs(nz - 0.2) < 0.05
    is_06 = abs(nz - 0.6) < 0.05
    is_08 = abs(nz - 0.8) < 0.05

    if is_02:
        layer_height = "0.10"
        init_layer = "0.10"
        top_shells = 7
        bottom_shells = 5
        outer_wall_speed = "50"
        inner_wall_speed = "80"
        elefant_foot = "0.10"
    elif is_06:
        layer_height = "0.24"
        init_layer = "0.30"
        top_shells = 3
        bottom_shells = 3
        outer_wall_speed = "90"
        inner_wall_speed = "145"
        elefant_foot = "0.15"
    elif is_08:
        layer_height = "0.32"
        init_layer = "0.40"
        top_shells = 3
        bottom_shells = 3
        outer_wall_speed = "60"
        inner_wall_speed = "80"
        elefant_foot = "0.15"
    else:
        layer_height = mode["petg_layer_height"] if is_petg else mode["pla_layer_height"]
        init_layer = "0.16" if float(layer_height) <= 0.10 else "0.20"
        top_shells = mode["top_shell_layers"]
        bottom_shells = mode["bottom_shell_layers"]
        outer_wall_speed = mode["outer_wall_speed"]
        inner_wall_speed = mode["inner_wall_speed"]
        elefant_foot = mode.get("elefant_foot_compensation", "0.08")

    adaptive_notes = []
    wall_loops = int(mode["wall_loops"])
    infill_pct = mode["sparse_infill_density"]
    bridge_speed = mode.get("bridge_speed", "25")

    if model_mesh is not None:
        extents = model_mesh.extents
        if max(extents) < 30.0 and not (is_06 or is_08):
            wall_loops = max(wall_loops, 4)
            adaptive_notes.append("Миниатюрный габарит (<30 мм) — стенки увеличены до 4 периметров.")
        if extents[0] > 160.0 or extents[1] > 160.0:
            adaptive_notes.append("Крупная площадь (>160 мм) — снимать деталь только после остывания PEI стола < 40°C.")

    # Smart Support & Cavity Protection logic from DFM Audit
    enable_support = 0
    support_build_plate_only = 0
    brim_type = "no_brim"
    brim_width = "0"

    if dfm_report is not None:
        ovh = dfm_report.get("overhangs", {})
        cav = dfm_report.get("cavities", {})
        if ovh.get("needs_external_supports", False):
            enable_support = 1
            adaptive_notes.append(f"Обнаружены внешние навесы ({ovh['external_overhang_area_mm2']} мм²) — включены древовидные поддержки.")
        else:
            adaptive_notes.append("Геометрия самонесущая (внешние навесы минимальны) — поддержки отключены для чистой поверхности.")

        if cav.get("has_internal_cavity", False):
            support_build_plate_only = 1
            bridge_speed = "25" if is_petg else "28"
            adaptive_notes.append("Обнаружена внутренняя полость — включен запрет поддержек внутри детали (support_on_build_plate_only=1) и выверена скорость мостов.")

        if dfm_report.get("needs_brim", False):
            brim_type = "outer_only"
            brim_width = "5"
            adaptive_notes.append(f"Малое пятно контакта ({dfm_report['bed_contact_area_mm2']} мм²) или высокая стройность — включена внешняя кайма 5 мм.")

    return {
        "mode_key": mode_key,
        "mode_title": mode["title"],
        "material_key": material_key,
        "nozzle_mm": round(float(nozzle_mm), 2),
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
        "bridge_flow": "0.95" if is_petg else "1",
        "elefant_foot_compensation": elefant_foot,
        "enable_support": enable_support,
        "support_on_build_plate_only": support_build_plate_only,
        "support_type": mode["support_type"],
        "support_style": mode.get("support_style", "tree_hybrid"),
        "tree_support_wall_count": mode.get("tree_support_wall_count", 1),
        "support_top_z_distance": mode.get("support_top_z_distance", "0.20"),
        "support_angle": mode["support_threshold_angle"],
        "brim_type": brim_type,
        "brim_width": brim_width,
        "brim_object_gap": "0.1",
        "rationale": mode["rationale"],
        "adaptive_notes": adaptive_notes
    }
