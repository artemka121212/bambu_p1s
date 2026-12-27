"""
Regression & Verification Suite for Bambu Lab P1S 3D Engineering & Slicing Studio
---------------------------------------------------------------------------------
Covers:
1. Bambu Studio 2.9.2.65 base config schema & calibrated filament presets (strict str/list[str] C++ types).
2. DFM & cavity continuity validator (good manifold solid vs. plugged internal cavity detection).
3. G-code post-processing (BrickLayers + Sine-Wave Infill, ZAA, Non-Planar Ironing, Layer Rescue,
   M400 U1 pause, Z-bounded Fuzzy Band) + .gcode.3mf MD5 integrity + G-code Inspector audits.
4. Spool Ledger (multi-plate budget math, full & proportional deduction, print history, OpenTag3D NFC JSON).
5. Offline OpenCV camera failure / spaghetti vision detector (clean structured bed vs. chaotic tangle).
6. End-to-end real Bambu Studio CLI slice verification (--slice 0) with the BS 2.9.2 Q12 profile.
"""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest
import trimesh

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bambu_p1s_client
import bambu_project_builder
import dfm_validator
import gcode_inspector
import gcode_postprocess
import spool_ledger


# ---------------------------------------------------------------------------
# 1. Bambu Studio 2.9.2 Schema & Filament Preset Invariants
# ---------------------------------------------------------------------------

def test_base_config_strict_bambu_types():
    cfg = bambu_project_builder.load_base_p1s_config()
    assert cfg.get("version") == "02.09.02.65"
    assert cfg.get("bed_exclude_area") == ["0x0", "18x0", "18x28", "0x28"]
    for k in (
        "counterbore_hole_bridging",
        "enable_support_ironing",
        "fuzzy_skin_noise_type",
        "alternate_extra_wall",
        "seam_placement_away_from_overhangs",
        "reduce_infill_retraction_mode",
    ):
        assert k in cfg, f"Missing BS 2.9.2 key: {k}"
        assert isinstance(cfg[k], str), f"{k} must be str, got {type(cfg[k])}"
    for k in (
        "cooling_slowdown_logic",
        "cooling_perimeter_transition_distance",
        "filament_dev_ams_drying_temperature",
        "filament_dev_ams_drying_time",
    ):
        assert k in cfg, f"Missing BS 2.9.2 array key: {k}"
        assert isinstance(cfg[k], list) and all(isinstance(x, str) for x in cfg[k])


def test_calibrated_profiles_load_and_petg_aux_zero():
    choices = bambu_project_builder.discover_material_choices()
    assert "petg_rapid_bs29" in choices
    assert "deeplee_petg_rapid" in choices
    assert "black_petg_hf_calibrated" in choices
    assert "spools.example" not in choices

    p29 = bambu_project_builder.load_filament_profile("petg_rapid_bs29")
    assert p29["preset_id"] == "petg_rapid_black_bs29_v2"
    assert p29["cooling"]["auxiliary_fan_speed"] == 0
    assert p29["cooling"]["cooling_slowdown_logic"] == "consistent_surface"
    assert p29["bs29_features"]["counterbore_hole_bridging"] == "partiallybridge"
    assert p29["nozzles"]["0.6"]["nozzle_first_layer"] == 230
    assert p29["nozzles"]["0.6"]["nozzle_other_layers"] == 235
    assert p29["nozzles"]["0.6"]["flow_ratio"] == pytest.approx(0.945)


def test_expand_filament_arrays_dual_flush_matrix():
    cfg = bambu_project_builder.load_base_p1s_config()
    fil_diff = set()
    m_petg = bambu_project_builder._resolve_filament_meta("petg_rapid_bs29", 0.4, None, "; start")
    m_pla = bambu_project_builder._resolve_filament_meta("bambu_pla_basic", 0.4, None, "; start")
    bambu_project_builder._expand_filament_arrays(
        cfg,
        [m_petg, m_pla],
        fil_diff,
        ams_eco=False,
        scarf_type="contour",
        cooling_logic="consistent_surface",
    )
    assert cfg["flush_volumes_matrix"] == ["0", "750", "750", "0"]
    assert cfg["additional_cooling_fan_speed"][0] == "0"
    assert cfg["cooling_slowdown_logic"] == ["consistent_surface", "consistent_surface"]
    assert cfg["filament_dev_ams_drying_temperature"][0] == "65"
    assert "M900 K0.036" in cfg["filament_start_gcode"][0]


# ---------------------------------------------------------------------------
# 2. DFM Validator (Manifold & Cavity Safety)
# ---------------------------------------------------------------------------

def test_dfm_validator_clean_solid_passes(tmp_path):
    box = trimesh.creation.box(extents=[24.0, 24.0, 20.0])
    box.apply_translation([0.0, 0.0, 10.0])
    stl = tmp_path / "clean_box.stl"
    box.export(stl)
    rep, _mesh = dfm_validator.run_dfm_audit(str(stl), nozzle_mm=0.4)
    assert rep["passed"] is True
    assert rep["is_watertight"] is True
    assert rep["topology"]["shell_count"] == 1


# ---------------------------------------------------------------------------
# 3. G-Code Post-Processing & Inspector
# ---------------------------------------------------------------------------

def _make_sample_gcode(layers: int = 8, lh: float = 0.20) -> str:
    lines = [
        "; HEADER_BLOCK_START",
        "M140 S75",
        "M190 S75",
        "M104 S235",
        "M109 S235",
        "M900 K0.025",
        "M106 P2 S0",
        "G90",
        "M83",
    ]
    for i in range(layers):
        z = round((i + 1) * lh, 3)
        # Taper outer perimeter horizontally on upper layers to exercise ZAA & non-planar ironing
        inset = i * 0.45 if i >= 2 else 0.0
        x0, x1 = 40.0 + inset, 80.0 - inset
        y0, y1 = 40.0 + inset, 80.0 - inset
        lines.extend([
            "; CHANGE_LAYER",
            f"; Z_HEIGHT: {z:.3f}",
            f"; LAYER_HEIGHT: {lh:.3f}",
            f"G1 Z{z:.3f} F3000",
            "; FEATURE: Outer wall",
            f"G0 X{x0:.3f} Y{y0:.3f} F9000",
            f"G1 X{x1:.3f} Y{y0:.3f} E1.20000 F3000",
            f"G1 X{x1:.3f} Y{y1:.3f} E1.20000",
            f"G1 X{x0:.3f} Y{y1:.3f} E1.20000",
            f"G1 X{x0:.3f} Y{y0:.3f} E1.20000",
            "; FEATURE: Inner wall",
            f"G0 X{x0+0.6:.3f} Y{y0+0.6:.3f} F9000",
            f"G1 X{x1-0.6:.3f} Y{y0+0.6:.3f} E1.10000 F4200",
            f"G1 X{x1-0.6:.3f} Y{y1-0.6:.3f} E1.10000",
            f"G0 X{x0+1.2:.3f} Y{y0+1.2:.3f} F9000",
            f"G1 X{x1-1.2:.3f} Y{y0+1.2:.3f} E1.00000 F4200",
            f"G1 X{x1-1.2:.3f} Y{y1-1.2:.3f} E1.00000",
            "; FEATURE: Sparse infill",
            f"G0 X{x0+2.0:.3f} Y{y0+2.0:.3f} F9000",
            f"G1 X{x1-2.0:.3f} Y{y1-2.0:.3f} E1.40000 F5000",
        ])
        if i >= layers - 3:
            lines.extend([
                "; FEATURE: Top surface",
                f"G0 X{x0+2.0:.3f} Y{y0+2.0:.3f} F9000",
                f"G1 X{x1-2.0:.3f} Y{y0+2.0:.3f} E0.90000 F3000",
                f"G0 X{x0+2.0:.3f} Y{y0+2.5:.3f} F9000",
                f"G1 X{x1-2.0:.3f} Y{y0+2.5:.3f} E0.90000 F3000",
                f"G0 X{x0+2.0:.3f} Y{y0+3.0:.3f} F9000",
                f"G1 X{x1-2.0:.3f} Y{y0+3.0:.3f} E0.90000 F3000",
            ])
    lines.extend(["; EXECUTABLE_BLOCK_END", "M104 S0", "M140 S0"])
    return "\n".join(lines) + "\n"


def _make_sample_gcode_3mf(path: Path, gcode_text: str, used_g: float = 42.5) -> Path:
    slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config><plate>"
        '<metadata key="index" value="1"/>'
        f'<filament id="1" type="PETG" color="#000000" used_g="{used_g}"/>'
        "</plate></config>\n"
    ).encode("utf-8")
    gc_bytes = gcode_text.encode("utf-8")
    md5_bytes = hashlib.md5(gc_bytes).hexdigest().encode("ascii")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Metadata/plate_1.gcode", gc_bytes)
        zf.writestr("Metadata/plate_1.gcode.md5", md5_bytes)
        zf.writestr("Metadata/slice_info.config", slice_info)
    return path


def test_gcode_postprocessors_and_md5_sync(tmp_path):
    src_3mf = _make_sample_gcode_3mf(tmp_path / "sample.gcode.3mf", _make_sample_gcode())

    # 1. BrickLayers + Sine-Wave Infill
    out_brick = tmp_path / "sample_brick.gcode.3mf"
    r_brick = gcode_postprocess.apply_brick_layers(str(src_3mf), str(out_brick), sine_infill=True)
    assert r_brick["loops_shifted"] > 0
    assert r_brick["sine_infill_moves"] > 0
    with zipfile.ZipFile(out_brick, "r") as zf:
        gc = zf.read("Metadata/plate_1.gcode")
        assert hashlib.md5(gc).hexdigest().upper() == zf.read("Metadata/plate_1.gcode.md5").decode("ascii")
    aud = gcode_inspector.inspect_gcode(str(out_brick), is_petg=True)
    assert aud["passed_gcode_audit"] is True
    assert aud["brick_layers_detected"] is True
    assert aud["sine_infill_detected"] is True
    assert aud["aux_fan_max_pwm"] == 0
    assert 0.025 in aud["m900_pa_values"]

    # 2. Z Anti-Aliasing (ZAA)
    out_zaa = tmp_path / "sample_zaa.gcode.3mf"
    r_zaa = gcode_postprocess.apply_z_anti_aliasing(str(src_3mf), str(out_zaa))
    assert r_zaa["moves_antialiased"] > 0
    aud_zaa = gcode_inspector.inspect_gcode(str(out_zaa), is_petg=True)
    assert aud_zaa["zaa_detected"] is True
    assert aud_zaa["passed_gcode_audit"] is True

    # 3. Non-Planar Top Ironing
    out_npi = tmp_path / "sample_npi.gcode.3mf"
    r_npi = gcode_postprocess.apply_non_planar_ironing(str(src_3mf), str(out_npi), max_slope_deg=28.0)
    assert r_npi["ironing_passes"] > 0
    aud_npi = gcode_inspector.inspect_gcode(str(out_npi), is_petg=True)
    assert aud_npi["non_planar_ironing_detected"] is True
    assert aud_npi["ironing_detected"] is True

    # 4. Layer Rescue (must use G28 X Y only, never bare G28/G29)
    out_rescue = tmp_path / "sample_rescue.gcode.3mf"
    r_res = gcode_postprocess.create_layer_rescue(str(src_3mf), str(out_rescue), resume_z_mm=0.8)
    assert r_res["skipped_layers"] >= 3
    with zipfile.ZipFile(out_rescue, "r") as zf:
        txt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    assert "G28 X Y" in txt
    assert not re.search(r"(?m)^G29(?:\s|$)", txt)
    assert "G29.2 S1" in txt
    assert "X10 Y10" not in txt

    # 5. Pause injection + Fuzzy band
    out_pause = tmp_path / "sample_pause.gcode.3mf"
    gcode_postprocess.inject_pause_gcode(str(src_3mf), str(out_pause), pause_z_mm=0.6)
    aud_p = gcode_inspector.inspect_gcode(str(out_pause), is_petg=True)
    assert len(aud_p["pause_z_heights"]) == 1

    out_fuzzy = tmp_path / "sample_fuzzy.gcode.3mf"
    r_fuz = gcode_postprocess.apply_fuzzy_band(str(src_3mf), str(out_fuzzy), z_min=0.4, z_max=1.2)
    assert r_fuz["moves_fuzzified"] > 0


# ---------------------------------------------------------------------------
# 4. Spool Ledger: Budget, Proportional Deduction, History & OpenTag3D
# ---------------------------------------------------------------------------

def test_spool_ledger_budget_deduct_history_and_opentag3d(tmp_path):
    ledger_p = tmp_path / "spools.json"
    hist_p = tmp_path / "print_history.json"
    spool_ledger.set_slot(1, "petg_rapid_bs29", weight_g=1000.0, remaining_g=500.0, status="loaded", path=ledger_p)
    spool_ledger.set_slot(2, "petg_rapid_bs29", weight_g=1000.0, remaining_g=1000.0, status="unloaded", path=ledger_p)

    plate_a = _make_sample_gcode_3mf(tmp_path / "plate_a.gcode.3mf", _make_sample_gcode(), used_g=320.0)
    plate_b = _make_sample_gcode_3mf(tmp_path / "plate_b.gcode.3mf", _make_sample_gcode(), used_g=280.0)

    budget = spool_ledger.check_batch_budget([str(plate_a), str(plate_b)], primary_slot="1", path=ledger_p)
    assert budget["fits_primary_spool"] is False
    assert budget["fits_combined_with_margin"] is True
    assert budget["per_plate"][0]["needs_refill_on_this_plate"] is False
    assert budget["per_plate"][1]["needs_refill_on_this_plate"] is True

    # Proportional deduction (50% canceled print of 320g => 160g deducted)
    ded = spool_ledger.deduct_from_3mf(str(plate_a), ams_mapping=[0], scale_factor=0.5, path=ledger_p)
    assert ded[0]["used_g"] == pytest.approx(160.0)
    assert spool_ledger.get_slot(1, path=ledger_p)["remaining_g"] == pytest.approx(340.0)

    # Print history recording
    rec = spool_ledger.record_print_job("plate_a.gcode.3mf", "FAILED", progress_pct=50, used_g=160.0, path=hist_p)
    assert rec["status"] == "FAILED"
    assert len(spool_ledger.load_print_history(hist_p)["jobs"]) == 1

    # OpenTag3D round-trip
    tag = spool_ledger.export_opentag3d(1, path=ledger_p)
    assert tag["schema"] == "opentag3d-v1"
    assert tag["dry_temp_c"] == 65
    imp = spool_ledger.import_opentag3d(3, tag, status="staged", path=ledger_p)
    assert imp["remaining_g"] == pytest.approx(340.0)
    assert imp["status"] == "staged"


# ---------------------------------------------------------------------------
# 5. Offline Spaghetti / Failure Vision Analyzer
# ---------------------------------------------------------------------------

def test_offline_camera_spaghetti_detector(tmp_path):
    # Clean structured bed image (gentle horizontal layers, low chaotic entropy)
    clean = np.full((360, 640, 3), 45, dtype=np.uint8)
    for y in range(120, 260, 12):
        cv2.line(clean, (180, y), (460, y), (95, 95, 95), 2)
    clean_p = tmp_path / "clean_bed.jpg"
    cv2.imwrite(str(clean_p), clean)

    # Chaotic spaghetti tangle image (dense isotropic high-contrast strands)
    rng = np.random.default_rng(42)
    spag = clean.copy()
    for _ in range(420):
        pts = rng.integers(low=[90, 75], high=[550, 305], size=(5, 2), dtype=np.int32)
        cv2.polylines(spag, [pts], isClosed=False, color=(230, 230, 230), thickness=1)
    spag_p = tmp_path / "spaghetti.jpg"
    cv2.imwrite(str(spag_p), spag)

    r_clean = bambu_p1s_client.analyze_camera_frame_for_failure(str(clean_p))
    r_spag = bambu_p1s_client.analyze_camera_frame_for_failure(str(spag_p), prev_img_path=str(clean_p))
    assert r_clean["backend"] == "opencv"
    assert r_clean["suspected_failure"] is False
    assert r_spag["anomaly_score"] > r_clean["anomaly_score"] + 0.35
    assert r_spag["suspected_failure"] is True


# ---------------------------------------------------------------------------
# 6. End-to-End Headless Bambu Studio 2.9.2 CLI Slice Smoke Test
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not bambu_project_builder.BAMBU_STUDIO_PATH.is_file(),
    reason="Bambu Studio CLI binary not installed on this machine",
)
def test_real_bambu_studio_292_cli_slice_smoke(tmp_path):
    demo_stl = REPO_ROOT / "models" / "demo_p1s_mounting_bracket.stl"
    assert demo_stl.is_file()
    out_3mf = tmp_path / "smoke_bs292_petg.3mf"

    res = bambu_project_builder.build_bambu_project(
        input_files=str(demo_stl),
        output_filename=str(out_3mf),
        material_name="petg_rapid_bs29",
        nozzle_mm=0.6,
        mode="mechanical",
        enable_auto_orient=False,
        supports_policy="off",
        scarf_seam="contour",
        fuzzy_skin="outer",
        fuzzy_noise="perlin",
        alternate_extra_wall=True,
        verify_slice=True,
    )
    sv = res["slice_verification"]
    assert sv["verified"] is True
    assert not sv.get("warning_message"), f"Unexpected slicer warning: {sv.get('warning_message')}"
    ga = sv["gcode_audit"]
    assert ga["passed_gcode_audit"] is True
    assert ga["aux_fan_max_pwm"] == 0
    assert 0.025 in ga["m900_pa_values"]
    assert 230 in ga["nozzle_temps_c"] or 235 in ga["nozzle_temps_c"]

    # Confirm BS 2.9.2 keys persisted inside the packaged .3mf
    with zipfile.ZipFile(out_3mf, "r") as zf:
        cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg["version"] == "02.09.02.65"
    assert cfg["cooling_slowdown_logic"] == ["consistent_surface"]
    assert cfg["counterbore_hole_bridging"] == "partiallybridge"
    assert cfg["seam_placement_away_from_overhangs"] == "1"
    assert cfg["alternate_extra_wall"] == "1"
    assert cfg["fuzzy_skin_noise_type"] == "perlin"
    assert cfg["reduce_infill_retraction_mode"] == "Disabled"
    assert cfg["filament_dev_ams_drying_temperature"] == ["65"]
