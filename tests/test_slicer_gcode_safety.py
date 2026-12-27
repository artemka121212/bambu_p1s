"""
Comprehensive Slicer, Auto-Orienter, G-Code Post-Processor & G-Code Inspector Regression Suite.
Covers every P0/P1 defect discovered and fixed during the studio overhaul.
"""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import auto_orienter
import bambu_project_builder
import gcode_inspector
import gcode_postprocess
import slicer_decision_engine


def _make_box_stl(tmp_path: Path, name: str = "box.stl", extents=(24.0, 24.0, 20.0)) -> Path:
    m = trimesh.creation.box(extents=list(extents))
    m.apply_translation([0.0, 0.0, extents[2] / 2.0])
    p = tmp_path / name
    m.export(p)
    return p


def _make_gcode_3mf(path: Path, plates: dict[int, str], used_g: float = 20.0) -> Path:
    plate_xml = []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, gtxt in plates.items():
            raw = gtxt.encode("utf-8")
            zf.writestr(f"Metadata/plate_{idx}.gcode", raw)
            zf.writestr(f"Metadata/plate_{idx}.gcode.md5", hashlib.md5(raw).hexdigest().upper().encode("ascii"))
            plate_xml.append(
                f'<plate><metadata key="index" value="{idx}"/>'
                f'<filament id="1" type="PETG" color="#000000" used_g="{used_g}"/></plate>'
            )
        zf.writestr(
            "Metadata/slice_info.config",
            ('<?xml version="1.0" encoding="UTF-8"?><config>' + "".join(plate_xml) + "</config>").encode("utf-8"),
        )
    return path


# ---------------------------------------------------------------------------
# 1. Decision Engine: Word-Boundary & Layer-Context Accuracy
# ---------------------------------------------------------------------------

def test_decision_engine_no_false_pla_or_layer_height_matches():
    # "plate", "plastic", "planar", "0.08 mm dovetail", "K0.024" MUST NOT misclassify as PLA or AESTHETIC/FAST_DRAFT!
    mode1, mat1, _ = slicer_decision_engine.analyze_user_prompt(
        "Print a mounting plate in black plastic with 0.08 mm dovetail clearance and K0.024 calibration"
    )
    assert "pla" not in mat1
    assert mode1 == "PRECISION_FIT"

    # Real PLA + explicit layer height should match
    mode2, mat2, _ = slicer_decision_engine.analyze_user_prompt("Cosmetic PLA figurine at 0.08mm layer height")
    assert "pla" in mat2
    assert mode2 == "AESTHETIC_HQ"

    # New profiles resolve cleanly
    mode3, mat3, _ = slicer_decision_engine.analyze_user_prompt("Use elegoo pla matte beige for an aesthetic vase")
    assert mat3 == "elegoo_pla_matte"
    assert mode3 == "AESTHETIC_HQ"
    _, mat4, _ = slicer_decision_engine.analyze_user_prompt("Print with white rapid petg cosmetic")
    assert mat4 == "deeplee_petg_rapid_white"


# ---------------------------------------------------------------------------
# 2. Bambu Project Builder: Exhaust PWM, White PETG Keys, PLA Guard, Enums, Dual, Orca
# ---------------------------------------------------------------------------

def test_builder_white_petg_all_cosmetic_keys_and_exhaust_pwm(tmp_path):
    stl = _make_box_stl(tmp_path, "white_case.stl")
    out_3mf = tmp_path / "white_case.3mf"
    bambu_project_builder.build_bambu_project(
        input_files=str(stl),
        output_filename=str(out_3mf),
        material_name="deeplee_petg_rapid_white",
        nozzle_mm=0.4,
        mode="aesthetic",
        enable_auto_orient=False,
        supports_policy="off",
        verify_slice=False,
    )
    with zipfile.ZipFile(out_3mf, "r") as zf:
        cfg = json.loads(zf.read("Metadata/project_settings.config"))

    # Exhaust PWM in filament_start_gcode MUST reflect 40% (~S102), NEVER inherited PLA S200!
    fsg = cfg["filament_start_gcode"][0]
    assert "M106 P3 S200" not in fsg
    assert "M106 P3 S102" in fsg
    assert "M900 K0.036" in fsg

    # Verify every cosmetic tuning key from deeplee_petg_rapid_white.json persisted
    assert cfg["nozzle_temperature_initial_layer"] == ["235"]
    assert cfg["nozzle_temperature"] == ["235"]
    assert cfg["nozzle_temperature_range_high"] == ["260"]
    assert cfg["filament_deretraction_speed"] == ["40"]
    assert cfg["filament_wipe_distance"] == ["2.5"]
    assert cfg["role_base_wipe_speed"] == "0"
    assert cfg["wipe_speed"] == "100%"
    assert cfg["max_travel_detour_distance"] == "50"
    assert cfg["wall_generator"] == "classic"
    assert cfg["sparse_infill_pattern"] == "crosshatch"
    assert cfg["sparse_infill_density"] == "8%"
    assert cfg["outer_wall_speed"] == "65"
    owa = cfg["outer_wall_acceleration"]
    assert owa == "2500" or (isinstance(owa, list) and all(x == "2500" for x in owa))
    assert cfg["additional_cooling_fan_speed"] == ["0"]
    assert cfg["infill_wall_overlap"] == "10%"

    # Zero ;;_mode diff corruption (orphan '_mode' token from old broken string concat)
    for entry in cfg["different_settings_to_system"]:
        assert ";;" not in entry
        tokens = [t for t in entry.split(";") if t]
        assert "_mode" not in tokens


def test_builder_pla_not_poisoned_by_petg_defaults_and_quiet_caps_exhaust(tmp_path):
    stl = _make_box_stl(tmp_path, "pla_part.stl")
    out_3mf = tmp_path / "pla_part.3mf"
    bambu_project_builder.build_bambu_project(
        input_files=str(stl),
        output_filename=str(out_3mf),
        material_name="deeplee_pla_plus_rapid",
        nozzle_mm=0.4,
        mode="standard",
        enable_auto_orient=False,
        supports_policy="off",
        quiet_mode=True,
        verify_slice=False,
    )
    with zipfile.ZipFile(out_3mf, "r") as zf:
        cfg = json.loads(zf.read("Metadata/project_settings.config"))

    assert cfg["nozzle_temperature"] == ["220"]
    assert cfg["textured_plate_temp"] == ["60"]
    assert cfg["reduce_infill_retraction"] == "1"
    # Quiet mode must cap exhaust PWM in filament_start_gcode to <= 30% (S77)
    fsg = cfg["filament_start_gcode"][0]
    m = re.search(r"M106\s+P3\s+S(\d+)", fsg)
    assert m is not None and int(m.group(1)) <= 77


def test_builder_enums_dual_aux_zero_pause_no_dup_and_slot2_collision(tmp_path):
    stl = _make_box_stl(tmp_path, "dual_part.stl")

    # --dual + --color-swap targeting Slot 2 must raise ValueError
    with pytest.raises(ValueError, match="Slot 2"):
        bambu_project_builder.build_bambu_project(
            input_files=str(stl),
            output_filename=str(tmp_path / "bad_dual.3mf"),
            material_name="petg_rapid_bs29",
            nozzle_mm=0.4,
            enable_auto_orient=False,
            dual_support_interface=True,
            color_swaps=[(2.0, 2)],
            verify_slice=False,
        )

    out_dual = tmp_path / "dual_ok.3mf"
    bambu_project_builder.build_bambu_project(
        input_files=str(stl),
        output_filename=str(out_dual),
        material_name="petg_rapid_bs29",
        nozzle_mm=0.4,
        enable_auto_orient=False,
        dual_support_interface=True,
        fuzzy_skin="outer",
        ironing="all",
        pause_at_z=[4.0],
        slicer="orca",
        z_contouring=True,
        verify_slice=False,
    )
    with zipfile.ZipFile(out_dual, "r") as zf:
        cfg = json.loads(zf.read("Metadata/project_settings.config"))
        has_custom_xml = "Metadata/custom_gcode_per_layer.xml" in zf.namelist()

    assert has_custom_xml is True
    assert cfg["fuzzy_skin"] == "external"
    assert cfg["ironing_type"] == "solid"
    # Dual PETG + PLA interface MUST keep aux fan = 0 on BOTH slots so PLA cooling doesn't warp PETG!
    assert cfg["additional_cooling_fan_speed"] == ["0", "0"]
    assert cfg["flush_volumes_matrix"] == ["0", "750", "750", "0"]
    # Pause is in custom_gcode_per_layer.xml, NOT duplicated in layer_change_gcode!
    assert "M400 U1" not in str(cfg.get("layer_change_gcode", ""))
    # OrcaSlicer Z-contouring flag injected cleanly
    assert cfg.get("z_contouring") == "1"


# ---------------------------------------------------------------------------
# 3. Auto-Orienter: Safe Z Limit & Oversized Rejection
# ---------------------------------------------------------------------------

def test_auto_orienter_rejects_oversized_and_preserves_input(tmp_path):
    tall_stl = _make_box_stl(tmp_path, "too_tall.stl", extents=(260.0, 260.0, 255.0))
    tall_mesh = trimesh.load(str(tall_stl), force="mesh")
    with pytest.raises(ValueError):
        auto_orienter.find_optimal_orientation(tall_mesh)

    normal_stl = _make_box_stl(tmp_path, "normal.stl", extents=(30.0, 20.0, 10.0))
    orig_bytes = normal_stl.read_bytes()
    out_stl = tmp_path / "oriented.stl"
    saved_path, res = auto_orienter.auto_orient_and_save(str(normal_stl), output_path=str(out_stl))
    assert Path(saved_path).exists()
    assert normal_stl.read_bytes() == orig_bytes
    assert res["mesh"].extents[2] <= 250.0


# ---------------------------------------------------------------------------
# 4. G-Code Post-Processor & Multi-Plate Inspector
# ---------------------------------------------------------------------------

def test_gcode_postprocess_arcs_m82_ironing_placement_and_zaa_overhangs(tmp_path):
    # M82 absolute extrusion must be rejected loudly
    m82_gc = "; HEADER\nG90\nM82\n; CHANGE_LAYER\n; Z_HEIGHT: 0.200\nG1 X50 Y50 E1.0 F3000\n"
    m82_3mf = _make_gcode_3mf(tmp_path / "m82.gcode.3mf", {1: m82_gc})
    with pytest.raises(ValueError, match="M82"):
        gcode_postprocess.apply_brick_layers(str(m82_3mf), str(tmp_path / "m82_out.gcode.3mf"))

    # G2/G3 arc linearization + non-planar ironing MUST inject strictly BEFORE ; MACHINE_END_GCODE_START
    gc_arc = "\n".join([
        "; HEADER",
        "M140 S75",
        "M104 S235",
        "M900 K0.036",
        "M106 P2 S0",
        "M106 P3 S102",
        "G90",
        "M83",
        "; CHANGE_LAYER",
        "; Z_HEIGHT: 0.200",
        "; LAYER_HEIGHT: 0.200",
        "G1 Z0.200 F3000",
        "; FEATURE: Outer wall",
        "G0 X60.000 Y50.000 F9000",
        "G2 X50.000 Y60.000 I-10.000 J0.000 E0.80000 F2400",
        "; FEATURE: Top surface",
        "G0 X45.000 Y45.000 F9000",
        "G1 X75.000 Y45.000 E1.00000 F2400",
        "G0 X45.000 Y46.000 F9000",
        "G1 X75.000 Y46.000 E1.00000 F2400",
        "; CHANGE_LAYER",
        "; Z_HEIGHT: 0.400",
        "; LAYER_HEIGHT: 0.200",
        "G1 Z0.400 F3000",
        "; FEATURE: Outer wall",
        "G0 X40.000 Y40.000 F9000",
        "G1 X80.000 Y40.000 E1.00000 F2400",
        "; FEATURE: Top surface",
        "G0 X46.000 Y46.000 F9000",
        "G1 X74.000 Y46.000 E1.00000 F2400",
        "G0 X46.000 Y47.000 F9000",
        "G1 X74.000 Y47.000 E1.00000 F2400",
        "; MACHINE_END_GCODE_START",
        "M104 S0",
        "M140 S0",
        "M620 S255",
        "; EXECUTABLE_BLOCK_END",
    ]) + "\n"
    src_3mf = _make_gcode_3mf(tmp_path / "arc.gcode.3mf", {1: gc_arc})
    out_npi = tmp_path / "arc_npi.gcode.3mf"
    gcode_postprocess.apply_non_planar_ironing(str(src_3mf), str(out_npi), max_slope_deg=35.0)
    with zipfile.ZipFile(out_npi, "r") as zf:
        txt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    end_idx = txt.find("; MACHINE_END_GCODE_START")
    npi_idx = txt.find("NON-PLANAR IRONING")
    if npi_idx != -1:
        assert npi_idx < end_idx, "Non-planar ironing must be injected BEFORE machine end G-code (M104 S0)!"

    # Linearization converts extruding G2 to G1 cleanly
    out_brick = tmp_path / "arc_brick.gcode.3mf"
    gcode_postprocess.apply_brick_layers(str(src_3mf), str(out_brick))
    with zipfile.ZipFile(out_brick, "r") as zf:
        btxt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    assert "G2 " not in btxt


def test_gcode_inspector_multiplate_isolation_cutter_segment_and_exhaust(tmp_path):
    # Plate 1 clean, Plate 2 has a cutter-zone crossing segment + excessive PETG exhaust S200
    p1 = (
        "M140 S75\nM104 S240\nM900 K0.036\nM106 P2 S0\nM106 P3 S102\nG90\nM83\n"
        "; CHANGE_LAYER\n; Z_HEIGHT: 0.200\nG1 Z0.200 F3000\n; FEATURE: Outer wall\n"
        "G0 X50 Y50 F9000\nG1 X90 Y50 E1.2 F3000\nG1 X90 Y90 E1.2\nG1 X50 Y90 E1.2\nG1 X50 Y50 E1.2\n"
        "; MACHINE_END_GCODE_START\nM104 S0\nM140 S0\n"
    )
    p2 = (
        "M140 S75\nM104 S240\nM900 K0.036\nM106 P2 S0\nM106 P3 S200\nG90\nM83\n"
        "; CHANGE_LAYER\n; Z_HEIGHT: 0.200\nG1 Z0.200 F3000\n; FEATURE: Outer wall\n"
        "G0 X0 Y10 F9000\nG1 X25 Y10 E1.0 F3000\n"  # crosses cutter zone [0..18] x [0..28]!
        "; MACHINE_END_GCODE_START\nM104 S0\nM140 S0\n"
    )
    multi_3mf = _make_gcode_3mf(tmp_path / "multi.gcode.3mf", {1: p1, 2: p2})
    rep = gcode_inspector.inspect_gcode(str(multi_3mf), is_petg=True)
    assert rep["plates_scanned"] == 2
    assert rep["exhaust_fan_max_pwm"] == 200
    assert rep["bed_exclusion_violations"] > 0
    assert rep["passed_gcode_audit"] is False
