"""
Multi-Printer (Bambu Lab P1S + X2D) & DeepLee / ELEGOO Filament Profile Verification Suite.
Includes real headless Bambu Studio 02.09.02.65 CLI slicing (--slice 0) on Bambu Lab X2D
for single-nozzle Rapid PETG, zero-purge dual-nozzle (--dual), 0.6 mm high-flow, and 65 C
active-chamber ELEGOO ASA/ABS.
"""

import json
import sys
import zipfile
from pathlib import Path
from unittest import mock

import pytest
import trimesh

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
PROFILES_DIR = REPO_ROOT / "profiles"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import assembly_core
import auto_orienter
import bambu_p1s_client
import bambu_project_builder
import dfm_validator
import gcode_inspector
import printer_profiles
import slicer_decision_engine
import spool_ledger


def _make_box_stl(tmp_path: Path, name: str = "x2d_cube.stl", extents=(24.0, 24.0, 20.0)) -> Path:
    m = trimesh.creation.box(extents=list(extents))
    m.apply_translation([0.0, 0.0, extents[2] / 2.0])
    p = tmp_path / name
    m.export(p)
    return p


def _make_overhang_stl(tmp_path: Path, name: str = "x2d_overhang.stl") -> Path:
    """Simple T-block with a clean overhang flange so --dual support interface actually generates."""
    stem = trimesh.creation.box(extents=[12.0, 16.0, 14.0])
    stem.apply_translation([0.0, 0.0, 7.0])
    cap = trimesh.creation.box(extents=[28.0, 16.0, 4.0])
    cap.apply_translation([0.0, 0.0, 16.0])
    mesh = trimesh.util.concatenate([stem, cap])
    p = tmp_path / name
    mesh.export(p)
    return p


# ---------------------------------------------------------------------------
# 1. Printer Profiles Registry & Envelope / Nesting / DFM / Auto-Orienter
# ---------------------------------------------------------------------------

def test_printer_profiles_registry_and_envelopes(monkeypatch):
    monkeypatch.delenv("DEFAULT_PRINTER", raising=False)
    assert printer_profiles.get_default_printer() == "p1s"
    assert printer_profiles.get_envelope("p1s", dual_nozzle=False) == (256.0, 256.0, 250.0)
    assert printer_profiles.get_envelope("x2d", dual_nozzle=False) == (256.0, 256.0, 260.0)
    assert printer_profiles.get_envelope("x2d", dual_nozzle=True) == (235.5, 256.0, 256.0)

    assert printer_profiles.get_base_config_path("p1s").exists()
    assert printer_profiles.get_base_config_path("x2d").exists()
    assert printer_profiles.get_ledger_path("p1s").name == "spools.json"
    assert printer_profiles.get_ledger_path("x2d").name == "spools_x2d.json"

    with pytest.raises(ValueError):
        printer_profiles.normalize_printer_key("unknown_printer")


def test_dfm_auto_orienter_and_nesting_respect_x2d_vs_p1s(tmp_path):
    # A 255 mm tall column exceeds P1S (250 mm safe Z) but FITS X2D single-nozzle (260 mm safe Z)!
    tall_col = _make_box_stl(tmp_path, "tall_255.stl", extents=(30.0, 30.0, 255.0))
    rep_p1s, _ = dfm_validator.run_dfm_audit(str(tall_col), nozzle_mm=0.4, printer="p1s")
    rep_x2d, _ = dfm_validator.run_dfm_audit(str(tall_col), nozzle_mm=0.4, printer="x2d")
    assert rep_p1s["fits_build_volume"] is False
    assert rep_x2d["fits_build_volume"] is True
    assert rep_x2d["printer"] == "x2d"

    # A 242 mm wide block fits X2D single-nozzle (256 mm) but exceeds X2D dual-nozzle common zone (235.5 mm)!
    wide_blk = _make_box_stl(tmp_path, "wide_242.stl", extents=(242.0, 242.0, 20.0))
    rep_x2d_s, _ = dfm_validator.run_dfm_audit(str(wide_blk), nozzle_mm=0.4, printer="x2d", dual_nozzle=False)
    rep_x2d_d, _ = dfm_validator.run_dfm_audit(str(wide_blk), nozzle_mm=0.4, printer="x2d", dual_nozzle=True)
    assert rep_x2d_s["fits_build_volume"] is True
    assert rep_x2d_d["fits_build_volume"] is False

    # Auto-orienter allows 255 mm tall X2D single-nozzle part cleanly
    tall_mesh = trimesh.load(str(tall_col), force="mesh")
    or_res = auto_orienter.find_optimal_orientation(tall_mesh, lock_z_axis=True, printer="x2d")
    assert or_res["mesh"].extents[2] <= 260.0

    # Plate nesting on X2D dual-nozzle MUST keep every part out of the 0..20.5 mm left main-nozzle-only strip!
    p_a = _make_box_stl(tmp_path, "nest_a.stl", extents=(40.0, 40.0, 15.0))
    p_b = _make_box_stl(tmp_path, "nest_b.stl", extents=(40.0, 40.0, 15.0))
    plates = assembly_core.auto_nest_parts_on_plates([str(p_a), str(p_b)], printer="x2d", dual_nozzle=True)
    assert len(plates) == 1
    for item in plates[0]["parts"]:
        min_x = item["x_mm"] - item["size_xy"][0] / 2.0
        assert min_x >= 20.5 - 1e-6, f"Part encroached into X2D 0..20.5 mm main-nozzle-only strip: min_x={min_x}"


# ---------------------------------------------------------------------------
# 2. New DeepLee / ELEGOO Filament Profiles & Decision Engine
# ---------------------------------------------------------------------------

def test_elegoo_and_deeplee_profiles_and_decision_engine():
    for fname in (
        "elegoo_petg_pro.json",
        "elegoo_asa_abs.json",
        "elegoo_tpu_95a.json",
        "petg_rapid_black_bs29_v2.json",
        "deeplee_pla_plus_rapid.json",
    ):
        p = PROFILES_DIR / fname
        assert p.exists(), f"Missing profile: {fname}"
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data.get("preset_id")
        assert "temperatures" in data

    # Safety invariants on new ELEGOO profiles
    petg_pro = bambu_project_builder.load_filament_profile("elegoo_petg_pro")
    assert petg_pro["cooling"]["auxiliary_fan_speed"] == 0

    asa = bambu_project_builder.load_filament_profile("elegoo_asa_abs")
    assert asa["cooling"]["auxiliary_fan_speed"] == 0
    assert asa["temperatures"]["chamber_temp_x2d"] == 65

    tpu = bambu_project_builder.load_filament_profile("elegoo_tpu_95a")
    assert tpu["ams_compatible"] is False
    assert tpu["cooling"]["auxiliary_fan_speed"] == 0

    # High-flow X2D overrides exist without altering P1S standard values
    bs29 = bambu_project_builder.load_filament_profile("petg_rapid_bs29")
    assert bs29["nozzles"]["0.4"]["max_volumetric_speed_mm3_s"] == 20.0
    assert bs29["nozzles"]["0.4"]["max_volumetric_speed_x2d_mm3_s"] == 26.0
    assert bs29["nozzles"]["0.6"]["max_volumetric_speed_mm3_s"] == 18.0
    assert bs29["nozzles"]["0.6"]["max_volumetric_speed_x2d_mm3_s"] == 30.0

    # Decision engine recognizes new ELEGOO materials
    _, m_pro, _ = slicer_decision_engine.analyze_user_prompt("Print watertight cover in ELEGOO PETG Pro")
    assert m_pro == "elegoo_petg_pro"
    _, m_asa, _ = slicer_decision_engine.analyze_user_prompt("Outdoor UV sun-resistant ASA mount for car")
    assert m_asa == "elegoo_asa_abs"
    _, m_tpu, _ = slicer_decision_engine.analyze_user_prompt("Flexible shock-absorbing TPU 95A bumper")
    assert m_tpu == "elegoo_tpu_95a"


# ---------------------------------------------------------------------------
# 3. X2D Telemetry Client & Spool Ledger (bowden slot + BAMBU_X2D_* + 120C/65C preheat)
# ---------------------------------------------------------------------------

def test_x2d_client_credentials_preheat_dual_nozzle_summary_and_rtsps_redaction(monkeypatch, tmp_path):
    monkeypatch.setenv("BAMBU_X2D_IP", "192.168.1.99")
    monkeypatch.setenv("BAMBU_X2D_SERIAL", "X2DTESTSERIAL99")
    monkeypatch.setenv("BAMBU_X2D_ACCESS_CODE", "SECRET99")

    cli = bambu_p1s_client.BambuP1SClient(printer="x2d")
    assert cli.printer_key == "x2d"
    assert cli.ip == "192.168.1.99"
    assert cli.serial == "X2DTESTSERIAL99"
    assert cli.ledger_path.name == "spools_x2d.json"

    # Dual-nozzle + active chamber telemetry summary
    summ = cli.get_formatted_summary(status={
        "gcode_state": "IDLE",
        "nozzle_diameter": ["0.4", "0.4"],
        "nozzle_type": "hardened_steel",
        "bed_temper": 35.0,
        "chamber_temper": 58.0,
        "chamber_target_temper": 65.0,
        "ams": {"tray_now": "255", "ams": []},
    })
    assert summ["printer"] == "Bambu Lab X2D"
    assert summ["printer_key"] == "x2d"
    assert summ["nozzle_diameter_mm"] == 0.4
    assert summ["nozzles_mm"] == [0.4, 0.4]
    assert summ["temperatures"]["chamber_target"] == 65.0

    # Preheat allows 120 C bed & 65 C chamber (M141 S65) on X2D, while rejecting >100 C bed / chamber on P1S!
    with mock.patch.object(cli, "_publish_mqtt_command", return_value=True):
        res_x2d = cli.preheat(bed_temp=110, nozzle_temp=180, chamber_temp=65, confirmed_by_user=True)
    assert res_x2d["sent"] is True
    assert "M140 S110" in res_x2d["gcode"]
    assert "M141 S65" in res_x2d["gcode"]

    p1s_cli = bambu_p1s_client.BambuP1SClient(ip="127.0.0.1", serial="P1STEST", access_code="12345678", printer="p1s")
    with pytest.raises(ValueError, match="100"):
        p1s_cli.preheat(bed_temp=110, confirmed_by_user=True)
    with pytest.raises(ValueError, match="chamber heating"):
        p1s_cli.preheat(bed_temp=75, chamber_temp=60, confirmed_by_user=True)

    # RTSPS camera failure MUST NOT leak access_code in error output!
    with mock.patch("cv2.VideoCapture") as m_vc, mock.patch("subprocess.run", side_effect=FileNotFoundError):
        m_vc.return_value.isOpened.return_value = False
        cam_res = cli.capture_camera_frame(str(tmp_path / "x2d_cam.jpg"))
    assert cam_res["success"] is False
    assert cam_res["transport"] == "rtsps"
    assert "SECRET99" not in cam_res["error"]


def test_spool_ledger_x2d_bowden_slot(tmp_path):
    x2d_ledger = tmp_path / "spools_x2d.json"
    assert spool_ledger.normalize_slot_key("bowden") == "bowden"
    assert spool_ledger.normalize_slot_key("nozzle2") == "bowden"
    entry = spool_ledger.set_slot("bowden", "deeplee_pla_plus_rapid", weight_g=1000.0, path=x2d_ledger)
    assert entry["slot"] == "bowden"
    got = spool_ledger.get_slot("aux", path=x2d_ledger)
    assert got is not None and got["profile"] == "deeplee_pla_plus_rapid"


# ---------------------------------------------------------------------------
# 4. REAL Headless Bambu Studio 02.09.02.65 CLI Slicing Tests on Bambu Lab X2D
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not bambu_project_builder.BAMBU_STUDIO_PATH.exists(),
    reason="Bambu Studio CLI not installed",
)
def test_x2d_real_cli_slice_single_petg_and_high_flow_06mm(tmp_path):
    stl = _make_box_stl(tmp_path, "x2d_box.stl", extents=(24.0, 24.0, 16.0))
    out_04 = tmp_path / "x2d_petg_04.3mf"
    res_04 = bambu_project_builder.build_bambu_project(
        input_files=str(stl),
        output_filename=str(out_04),
        material_name="petg_rapid_bs29",
        nozzle_mm=0.4,
        mode="precision",
        enable_auto_orient=False,
        supports_policy="off",
        verify_slice=True,
        printer="x2d",
    )
    assert res_04["slice_verification"]["verified"] is True, res_04["slice_verification"]
    assert res_04["slice_verification"]["warning_message"] == ""
    assert res_04["slice_verification"]["exact_weight_g"] > 0.0
    assert res_04["slice_verification"]["gcode_audit"]["printer"] == "x2d"
    assert res_04["slice_verification"]["gcode_audit"]["passed_gcode_audit"] is True

    with zipfile.ZipFile(out_04, "r") as zf:
        cfg_04 = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_04["printer_model"] == "Bambu Lab X2D"
    assert cfg_04["nozzle_diameter"] == ["0.4", "0.4"]
    assert cfg_04["filament_max_volumetric_speed"] == ["26.0"]
    assert cfg_04["additional_cooling_fan_speed"] == ["0"]

    # Also verify 0.6 mm nozzle on X2D unlocks 30 mm^3/s and slices cleanly!
    out_06 = tmp_path / "x2d_petg_06.3mf"
    res_06 = bambu_project_builder.build_bambu_project(
        input_files=str(stl),
        output_filename=str(out_06),
        material_name="petg_rapid_bs29",
        nozzle_mm=0.6,
        mode="mechanical",
        enable_auto_orient=False,
        supports_policy="off",
        verify_slice=True,
        printer="x2d",
    )
    assert res_06["slice_verification"]["verified"] is True, res_06["slice_verification"]
    assert res_06["slice_verification"]["warning_message"] == ""
    with zipfile.ZipFile(out_06, "r") as zf:
        cfg_06 = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_06["nozzle_diameter"] == ["0.6", "0.6"]
    assert cfg_06["filament_max_volumetric_speed"] == ["30.0"]


@pytest.mark.skipif(
    not bambu_project_builder.BAMBU_STUDIO_PATH.exists(),
    reason="Bambu Studio CLI not installed",
)
def test_x2d_real_cli_slice_dual_nozzle_zero_purge_and_asa_active_chamber(tmp_path):
    # A) X2D --dual (Main Nozzle 1 = PETG, Aux Bowden Nozzle 2 = PLA breakaway, 0 mm^3 cross-nozzle flush!)
    ovh = _make_overhang_stl(tmp_path, "x2d_ovh.stl")
    out_dual = tmp_path / "x2d_dual_breakaway.3mf"
    res_dual = bambu_project_builder.build_bambu_project(
        input_files=str(ovh),
        output_filename=str(out_dual),
        material_name="petg_rapid_bs29",
        nozzle_mm=0.4,
        mode="mechanical",
        enable_auto_orient=False,
        dual_support_interface=True,
        verify_slice=True,
        printer="x2d",
    )
    assert res_dual["slice_verification"]["verified"] is True, res_dual["slice_verification"]
    assert res_dual["slice_verification"]["warning_message"] == ""
    with zipfile.ZipFile(out_dual, "r") as zf:
        cfg_dual = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_dual["filament_nozzle_map"] == ["1", "2"]
    assert cfg_dual["flush_volumes_matrix"] == ["0", "0", "0", "0"]
    assert cfg_dual["flush_volumes_vector"] == ["0", "0", "0", "0"]
    assert cfg_dual["additional_cooling_fan_speed"] == ["0", "0"]

    # B) X2D ELEGOO ASA/ABS with 65 C Active Chamber Heating (M141 S65 in G-code!)
    box = _make_box_stl(tmp_path, "x2d_asa_box.stl", extents=(24.0, 24.0, 16.0))
    out_asa = tmp_path / "x2d_asa_65c.3mf"
    res_asa = bambu_project_builder.build_bambu_project(
        input_files=str(box),
        output_filename=str(out_asa),
        material_name="elegoo_asa_abs",
        nozzle_mm=0.4,
        mode="mechanical",
        enable_auto_orient=False,
        supports_policy="off",
        verify_slice=True,
        printer="x2d",
    )
    assert res_asa["slice_verification"]["verified"] is True, res_asa["slice_verification"]
    assert res_asa["slice_verification"]["warning_message"] == ""
    with zipfile.ZipFile(out_asa, "r") as zf:
        cfg_asa = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_asa["chamber_temperatures"] == ["65"]
    assert cfg_asa["textured_plate_temp"] == ["100"]
    ga = res_asa["slice_verification"]["gcode_audit"]
    assert ga["printer"] == "x2d"
    assert 65 in ga["chamber_temps_c"], f"Expected M141 S65 in X2D ASA G-code; got {ga['chamber_temps_c']}"
