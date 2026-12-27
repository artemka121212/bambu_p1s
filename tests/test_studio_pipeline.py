"""
Regression & Verification Suite for Bambu Lab P1S 3D Engineering & Slicing Agent
--------------------------------------------------------------------------------
Covers:
1. Bambu Studio 2.9.2.65 P1S base config schema & calibrated filament presets (strict str/list[str] types).
2. DeepLee / ELEGOO P1S filament profiles (Rapid PETG, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A).
3. DFM & cavity continuity validator + project workspace scaffolder.
4. G-code post-processing (BrickLayers + Sine-Wave Infill, ZAA, Non-Planar Ironing, Layer Rescue,
   M400 U1 pause, Z-bounded Fuzzy Band) + .gcode.3mf MD5 integrity + G-code Inspector audits.
5. End-to-end real headless Bambu Studio CLI slice verification (--slice 0) with the BS 2.9.2 Q12 profile.
"""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest
import trimesh

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bambu_project_builder
import dfm_validator
import gcode_inspector
import gcode_postprocess
import project_manager
import setup_doctor
import slicer_decision_engine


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


def test_calibrated_profiles_load_and_safety_invariants():
    choices = bambu_project_builder.discover_material_choices()
    for key in (
        "petg_rapid_bs29",
        "deeplee_petg_rapid",
        "deeplee_petg_rapid_white",
        "black_petg_hf_calibrated",
        "deeplee_pla_plus_rapid",
        "elegoo_pla_matte",
        "elegoo_petg_pro",
        "elegoo_asa_abs",
        "elegoo_tpu_95a",
    ):
        assert key in choices, f"Expected profile '{key}' to be discoverable"

    p29 = bambu_project_builder.load_filament_profile("petg_rapid_bs29")
    assert p29["preset_id"] == "petg_rapid_black_bs29_v2"
    assert p29["cooling"]["auxiliary_fan_speed"] == 0
    assert p29["cooling"]["cooling_slowdown_logic"] == "consistent_surface"
    assert p29["bs29_features"]["counterbore_hole_bridging"] == "partiallybridge"
    assert p29["nozzles"]["0.6"]["nozzle_first_layer"] == 230
    assert p29["nozzles"]["0.6"]["nozzle_other_layers"] == 235
    assert p29["nozzles"]["0.6"]["flow_ratio"] == pytest.approx(0.945)

    for key in ("elegoo_petg_pro", "elegoo_asa_abs", "elegoo_tpu_95a"):
        prof = bambu_project_builder.load_filament_profile(key)
        assert prof["cooling"]["auxiliary_fan_speed"] == 0
    assert bambu_project_builder.load_filament_profile("elegoo_tpu_95a")["ams_compatible"] is False

    _, m_pro, _ = slicer_decision_engine.analyze_user_prompt("Watertight cover in ELEGOO PETG Pro")
    assert m_pro == "elegoo_petg_pro"
    _, m_asa, _ = slicer_decision_engine.analyze_user_prompt("Outdoor UV ASA bracket")
    assert m_asa == "elegoo_asa_abs"
    _, m_tpu, _ = slicer_decision_engine.analyze_user_prompt("Flexible TPU 95A bumper")
    assert m_tpu == "elegoo_tpu_95a"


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
# 2. DFM Validator & Project Manager Scaffold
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


def test_project_manager_slug_validation_and_scaffold(tmp_path, monkeypatch):
    monkeypatch.setattr(project_manager, "PROJECTS_DIR", tmp_path / "projects")
    with pytest.raises(ValueError):
        project_manager.sanitize_slug("../escape")
    with pytest.raises(ValueError):
        project_manager.sanitize_slug("bad{inject}")

    proj_dir = project_manager.init_project("clean_bracket_v2")
    for sub in ("src", "models", "plates", "docs", "previews"):
        assert (proj_dir / sub).is_dir()
    src_text = (proj_dir / "src" / "generator.py").read_text(encoding="utf-8")
    assert "2.10" in src_text


def test_setup_doctor_report_env_write_and_install_gate(tmp_path):
    rep = setup_doctor.run_doctor(repo_root=REPO_ROOT)
    assert rep["os"] in ("windows", "macos", "linux")
    assert "python" in rep and "apps" in rep and "recommended_plugins" in rep
    for req_app in ("git", "bambu_studio", "blender", "orca_slicer"):
        assert req_app in rep["apps"]
        assert rep["apps"][req_app]["install_cmd"]
        assert rep["apps"][req_app]["url"].startswith("https://")
    assert len(rep["recommended_plugins"]) >= 2

    # Safety gate: OS app installer MUST require confirmed=True
    with pytest.raises(PermissionError, match="SAFETY GATE"):
        setup_doctor.install_missing_apps(rep, confirmed=False)

    # Auto-write .env preserves custom comments and writes detected paths cleanly
    fake_env = tmp_path / ".env"
    fake_env.write_text("# User custom comment\n", encoding="utf-8")
    setup_doctor.write_detected_env(rep, env_path=fake_env)
    txt = fake_env.read_text(encoding="utf-8")
    assert "# User custom comment" in txt
    if rep["apps"]["blender"]["installed"]:
        assert "BLENDER_EXE=" in txt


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

    out_zaa = tmp_path / "sample_zaa.gcode.3mf"
    r_zaa = gcode_postprocess.apply_z_anti_aliasing(str(src_3mf), str(out_zaa))
    assert r_zaa["moves_antialiased"] > 0
    aud_zaa = gcode_inspector.inspect_gcode(str(out_zaa), is_petg=True)
    assert aud_zaa["zaa_detected"] is True
    assert aud_zaa["passed_gcode_audit"] is True

    out_npi = tmp_path / "sample_npi.gcode.3mf"
    r_npi = gcode_postprocess.apply_non_planar_ironing(str(src_3mf), str(out_npi), max_slope_deg=28.0)
    assert r_npi["ironing_passes"] > 0
    aud_npi = gcode_inspector.inspect_gcode(str(out_npi), is_petg=True)
    assert aud_npi["non_planar_ironing_detected"] is True
    assert aud_npi["ironing_detected"] is True

    out_rescue = tmp_path / "sample_rescue.gcode.3mf"
    r_res = gcode_postprocess.create_layer_rescue(str(src_3mf), str(out_rescue), resume_z_mm=0.8)
    assert r_res["skipped_layers"] >= 3
    with zipfile.ZipFile(out_rescue, "r") as zf:
        txt = zf.read("Metadata/plate_1.gcode").decode("utf-8")
    assert "G28 X Y" in txt
    assert not re.search(r"(?m)^G29(?:\s|$)", txt)
    assert "G29.2 S1" in txt
    assert "X10 Y10" not in txt

    out_pause = tmp_path / "sample_pause.gcode.3mf"
    gcode_postprocess.inject_pause_gcode(str(src_3mf), str(out_pause), pause_z_mm=0.6)
    aud_p = gcode_inspector.inspect_gcode(str(out_pause), is_petg=True)
    assert len(aud_p["pause_z_heights"]) == 1

    out_fuzzy = tmp_path / "sample_fuzzy.gcode.3mf"
    r_fuz = gcode_postprocess.apply_fuzzy_band(str(src_3mf), str(out_fuzzy), z_min=0.4, z_max=1.2)
    assert r_fuz["moves_fuzzified"] > 0


# ---------------------------------------------------------------------------
# 4. End-to-End Headless Bambu Studio 2.9.2 CLI Slice Smoke Test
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
