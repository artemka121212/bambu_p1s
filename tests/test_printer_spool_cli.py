"""
Comprehensive P1S Printer Safety, Spool Ledger, ComfyUI & Project Manager Regression Suite.
"""

import json
import sys
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bambu_p1s_client
import comfy_3d_client
import project_manager
import spool_ledger


def _make_multi_plate_3mf(path: Path) -> Path:
    slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<config>"
        '<plate><metadata key="index" value="1"/>'
        '<filament id="1" type="PETG" color="#000000" used_g="0.0"/>'
        '<filament id="2" type="PETG" color="#FFFFFF" used_g="25.0"/>'
        "</plate>"
        '<plate><metadata key="index" value="2"/>'
        '<filament id="1" type="PETG" color="#000000" used_g="40.0"/>'
        "</plate>"
        "</config>"
    ).encode("utf-8")
    proj_cfg = json.dumps({"nozzle_diameter": ["0.4"], "printer_settings_id": "Bambu Lab P1S 0.4 nozzle"}).encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Metadata/slice_info.config", slice_info)
        zf.writestr("Metadata/project_settings.config", proj_cfg)
    return path


# ---------------------------------------------------------------------------
# 1. Bambu P1S Client: Confirmation Gates, PLA Drying Guard, Offline Safety, Toast Injection
# ---------------------------------------------------------------------------

def test_p1s_physical_safety_gates_require_confirmation(tmp_path):
    cli = bambu_p1s_client.BambuP1SClient(ip="127.0.0.1", serial="TESTSERIAL", access_code="12345678")
    dummy = tmp_path / "dummy.3mf"
    dummy.write_bytes(b"PK")

    with pytest.raises(PermissionError):
        cli.control_print("stop")
    with pytest.raises(PermissionError):
        cli.control_print("resume")
    with pytest.raises(PermissionError):
        cli.set_speed("sport")
    with pytest.raises(PermissionError):
        cli.upload_file_ftps(str(dummy))
    with pytest.raises(PermissionError):
        cli.start_print("/dummy.3mf")
    with pytest.raises(PermissionError):
        cli.start_drying(temp=50)
    with pytest.raises(PermissionError):
        cli.delete_sd_file("/dummy.3mf")


def test_p1s_drying_blocks_over_65c_and_blocks_pla_thermal_meltdown():
    cli = bambu_p1s_client.BambuP1SClient(ip="127.0.0.1", serial="TESTSERIAL", access_code="12345678")

    # >65 C rejected on AMS 2 Pro unless allow_ams_ht=True
    with pytest.raises(ValueError, match="65"):
        cli.start_drying(temp=75, confirmed_by_user=True, skip_precheck=True)

    # 65 C drying blocked whenever ANY loaded AMS slot has PLA!
    fake_status = {
        "gcode_state": "IDLE",
        "ams": {
            "tray_now": "255",
            "ams": [{
                "id": "0",
                "humidity": "4",
                "tray": [
                    {"id": "0", "tray_type": "PLA", "tray_sub_brands": "PLA+"},
                    {"id": "1", "tray_type": "PETG", "tray_sub_brands": "PETG Rapid"},
                ],
            }],
        },
    }
    with mock.patch.object(cli, "get_status", return_value=fake_status):
        with pytest.raises(RuntimeError, match="PLA"):
            cli.start_drying(temp=65, confirmed_by_user=True)


def test_p1s_offline_summary_deep_merge_sd_sanitize_and_preflight(tmp_path):
    cli = bambu_p1s_client.BambuP1SClient(ip="127.0.0.1", serial="TESTSERIAL", access_code="12345678")

    # Empty telemetry MUST report OFFLINE and bed_safe_to_remove=False!
    off = cli.get_formatted_summary(status={})
    assert off["reachable"] is False
    assert off["state"] == "OFFLINE"
    assert off["bed_safe_to_remove"] is False

    # Deep merge preserves nested ams.ams across partial delta
    base = {"ams": {"ams": [{"id": "0", "humidity": "4"}], "tray_now": "0"}, "bed_temper": 75}
    bambu_p1s_client._deep_merge(base, {"ams": {"tray_now": "255"}, "bed_temper": 38})
    assert len(base["ams"]["ams"]) == 1
    assert base["ams"]["tray_now"] == "255"
    assert base["bed_temper"] == 38

    # SD path sanitization blocks traversal, CRLF, and protected folders
    with pytest.raises(ValueError):
        bambu_p1s_client._sanitize_sd_path("/../etc/passwd")
    with pytest.raises(ValueError):
        bambu_p1s_client._sanitize_sd_path("/foo.3mf\r\nDELE /bar.3mf")
    with pytest.raises(PermissionError):
        bambu_p1s_client._sanitize_sd_path("/recorder/clip.mp4", require_printable=True)

    # Material matching distinguishes SUPPORT FOR PLA vs plain PLA
    assert bambu_p1s_client._material_family_match("SUPPORT FOR PLA", "PLA Basic", "PLA") is False
    assert bambu_p1s_client._material_family_match("PLA", "PLA Basic", "PLA") is True
    assert bambu_p1s_client._material_family_match("PETG", "PETG Rapid", "PETG") is True

    # Preflight blocks unsliced 3MF and active drying, and supports external spool 254
    unsliced = tmp_path / "unsliced.3mf"
    with zipfile.ZipFile(unsliced, "w") as zf:
        zf.writestr("Metadata/model_settings.config", "<config></config>")
    mock_online = cli.get_formatted_summary(status={
        "gcode_state": "IDLE",
        "nozzle_diameter": "0.4",
        "bed_temper": 25.0,
        "ams": {"tray_now": "255", "ams": [{"id": "0", "humidity": "4", "dry_time": 120, "tray": []}]},
        "vt_tray": {"tray_type": "PETG", "tray_sub_brands": "Rapid", "remain": 80, "tray_weight": 1000},
    })
    with mock.patch.object(cli, "get_formatted_summary", return_value=mock_online):
        pf = cli.preflight_check(str(unsliced))
    assert pf["passed"] is False
    assert any("NOT sliced" in b for b in pf["blockers"])
    assert any("drying" in b.lower() for b in pf["blockers"])


def test_p1s_toast_uses_env_vars_and_blocks_powershell_injection():
    with mock.patch("sys.platform", "win32"), mock.patch("subprocess.run") as m_run:
        m_run.return_value = mock.Mock(returncode=0)
        evil_title = "Job\u2019; Start-Process calc; $(whoami)"
        evil_msg = "Msg 'quoted' `backtick`"
        res = bambu_p1s_client.send_notification(evil_title, evil_msg, enable_toast=True, enable_telegram=False)
    assert res["toast"] is True
    args, kwargs = m_run.call_args
    cmd_str = " ".join(args[0])
    assert "Start-Process" not in cmd_str
    assert "whoami" not in cmd_str
    assert "$env:P1S_TOAST_TITLE" in cmd_str
    assert kwargs["env"]["P1S_TOAST_TITLE"] == evil_title


# ---------------------------------------------------------------------------
# 2. Spool Ledger: Zero-Gram Extruder Alignment, Multi-Plate Budget, Corrupt Guard, PLA Drying
# ---------------------------------------------------------------------------

def test_spool_ledger_extruder_alignment_multiplate_corrupt_and_pla_tag(tmp_path):
    ledger_p = tmp_path / "spools.json"
    spool_ledger.set_slot(1, "deeplee_pla_plus_rapid", weight_g=1000.0, remaining_g=900.0, status="loaded", path=ledger_p)
    spool_ledger.set_slot(2, "petg_rapid_bs29", weight_g=1000.0, remaining_g=500.0, status="loaded", path=ledger_p)

    # PLA OpenTag3D must default to safe 50 C drying (NOT 65 C!) and never #NONE
    pla_tag = spool_ledger.export_opentag3d(1, path=ledger_p)
    assert pla_tag["dry_temp_c"] == 50
    assert pla_tag["color_hex"].startswith("#") and "NONE" not in pla_tag["color_hex"]

    # Extruder 1 = 0 g, Extruder 2 = 25 g with ams_mapping=[0, 1] -> MUST deduct from Slot 2, NOT Slot 1!
    m3mf = _make_multi_plate_3mf(tmp_path / "multi_plate.gcode.3mf")
    res = spool_ledger.deduct_from_3mf(str(m3mf), ams_mapping=[0, 1], plate_index=1, path=ledger_p)
    assert len(res) == 1
    assert res[0]["slot"] == "2"
    assert res[0]["used_g"] == pytest.approx(25.0)
    assert spool_ledger.get_slot(1, path=ledger_p)["remaining_g"] == pytest.approx(900.0)
    assert spool_ledger.get_slot(2, path=ledger_p)["remaining_g"] == pytest.approx(475.0)

    # Multi-plate budget sums BOTH Plate 1 (25 g) + Plate 2 (40 g) = 65 g AND auto-selects PETG Slot 2!
    bud = spool_ledger.check_batch_budget([str(m3mf)], primary_slot=None, path=ledger_p)
    assert bud["primary_slot"] == "2"
    assert bud["required_total_g"] == pytest.approx(65.0)
    assert len(bud["per_plate"]) == 2

    # Unknown profile typo rejected unless allow_custom=True
    with pytest.raises(ValueError, match="Unknown filament profile"):
        spool_ledger.set_slot(3, "nonexistent_typo_profile", path=ledger_p)

    # Corrupt JSON MUST raise RuntimeError rather than silently wiping ledger
    corrupt_p = tmp_path / "corrupt.json"
    corrupt_p.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Corrupt"):
        spool_ledger.load_ledger(corrupt_p)


# ---------------------------------------------------------------------------
# 3. ComfyUI Client & Project Manager Hardening
# ---------------------------------------------------------------------------

def test_comfy_client_shell_count_check_no_root_output_and_slug_validation(tmp_path):
    # ROOT_DIR / "output" must NOT be in COMFY_OUTPUT_DIRS
    assert (REPO_ROOT / "output") not in comfy_3d_client.COMFY_OUTPUT_DIRS

    # Traversal model_name rejected
    with pytest.raises(ValueError):
        comfy_3d_client.sanitize_model_name("../../evil")

    # _postprocess_raw_mesh keeps GeometryPack output when topology.shell_count == 1 (NO voxel fallback!)
    good_report = {"is_watertight": True, "topology": {"shell_count": 1}, "passed": True}
    with mock.patch.object(comfy_3d_client, "polish_mesh_geometrypack", return_value=good_report) as m_pol, \
         mock.patch("blender_mesh_tools.repair_and_remesh") as m_vox:
        rep = comfy_3d_client._postprocess_raw_mesh("in.stl", str(tmp_path / "out.stl"), postprocess="crisp")
    assert rep is good_report
    m_pol.assert_called_once()
    m_vox.assert_not_called()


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
