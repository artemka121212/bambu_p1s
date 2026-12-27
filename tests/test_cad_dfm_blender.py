"""
Comprehensive CAD, DFM, Assembly, Generator & Blender/manifold3d Regression Suite.
Verifies exact geometry, cavity continuity, collision detection, and injection safety.
"""

import math
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
import trimesh
from shapely.geometry import Polygon

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import assembly_core
import blender_mesh_tools
import cad_core
import calibration_suite
import cylinder_projector
import dfm_validator
import relief_generator
import render_visual_qa
import reverse_engineer


# ---------------------------------------------------------------------------
# 1. DFM Validator: Plugged Bore vs Gridfinity/Hollow, Exact Overhangs, Wall & Z Limit
# ---------------------------------------------------------------------------

def test_dfm_plugged_tube_fails_while_gridfinity_bin_passes(tmp_path):
    from build123d import Align, BuildPart, Cylinder, Locations, export_stl

    # Plugged mid-bore tube: hollow bottom and top, solid plug in middle -> MUST FAIL!
    with BuildPart() as outer:
        Cylinder(radius=16.0, height=40.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
    with BuildPart() as bot_hole:
        with Locations((0, 0, 2.0)):
            Cylinder(radius=11.0, height=15.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
    with BuildPart() as top_hole:
        with Locations((0, 0, 24.0)):
            Cylinder(radius=11.0, height=20.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
    plugged = outer.part - bot_hole.part - top_hole.part
    plugged_stl = tmp_path / "plugged_tube.stl"
    export_stl(plugged, str(plugged_stl))
    rep_plug, _ = dfm_validator.run_dfm_audit(str(plugged_stl), nozzle_mm=0.4)
    assert rep_plug["cavities"]["plugged_cavity_detected"] is True
    assert rep_plug["passed"] is False

    # Gridfinity 1x1x4 bin with magnet holes (legitimate floor transition) -> MUST PASS!
    gf = assembly_core.make_gridfinity_bin(1, 1, 4, magnet_holes=True)
    gf_stl = tmp_path / "gf_1x1.stl"
    export_stl(gf, str(gf_stl))
    rep_gf, _ = dfm_validator.run_dfm_audit(str(gf_stl), nozzle_mm=0.4)
    assert rep_gf["cavities"]["plugged_cavity_detected"] is False
    assert rep_gf["is_watertight"] is True


def test_dfm_exact_overhang_math_ungrounded_and_safe_z_limit(tmp_path):
    # Ungrounded box (Z_min = 5.0) must fail
    floating = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    floating.apply_translation([0.0, 0.0, 15.0])
    f_stl = tmp_path / "floating.stl"
    floating.export(f_stl)
    rep_f, _ = dfm_validator.run_dfm_audit(str(f_stl), nozzle_mm=0.4)
    assert rep_f["passed"] is False

    # Too tall for P1S usable Z (252 mm > 250 mm) must fail
    tall = trimesh.creation.box(extents=[40.0, 40.0, 252.0])
    tall.apply_translation([0.0, 0.0, 126.0])
    t_stl = tmp_path / "tall.stl"
    tall.export(t_stl)
    rep_t, _ = dfm_validator.run_dfm_audit(str(t_stl), nozzle_mm=0.4)
    assert rep_t["passed"] is False

    # Overhang monotonicity: steep_65_pct <= overhang_45_pct ALWAYS
    cone = trimesh.creation.cone(radius=15.0, height=20.0, sections=48)
    # Invert cone so sloped wall is an overhang
    cone.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [1, 0, 0]))
    cone.apply_translation([0.0, 0.0, -cone.bounds[0][2]])
    ovh = dfm_validator.analyze_overhangs_and_ceilings(cone)
    assert ovh["steep_overhang_65_area_mm2"] <= ovh["overhang_45_area_mm2"] + 1e-6


# ---------------------------------------------------------------------------
# 2. CAD Core & Assembly Core Geometric Accuracy
# ---------------------------------------------------------------------------

def test_cad_core_teardrop_counterbore_snap_and_hinge():
    face = cad_core.make_teardrop_face(radius=5.0, truncate_bridge=True)
    normal = face.normal_at()
    assert normal.Z > 0.99, f"Teardrop face normal must be +Z, got {normal}"

    cb = cad_core.make_sacrificial_counterbore_cutter(
        head_diam=6.4, head_depth=3.0, shaft_diam=3.4, total_depth=10.0, layer_height=0.20
    )
    bb = cb.bounding_box()
    assert max(abs(bb.min.X), abs(bb.max.X), abs(bb.min.Y), abs(bb.max.Y)) <= 3.25

    snap_solid = cad_core.make_cantilever_snap_fit(beam_length=14.0, beam_width=6.0, base_thick=1.6, material="PETG")
    assert snap_solid.volume > 0

    hinge = cad_core.make_pip_hinge(total_length=32.0, knuckle_od=8.0, clearance=0.32)
    assert hinge.volume > 0


def test_assembly_core_gridfinity_2x2_opengrid_butterfly_threads_and_collision(tmp_path):
    # Multi-cell Gridfinity 2x2x4 (previously crashed on fillet/chamfer!)
    gf22 = assembly_core.make_gridfinity_bin(2, 2, 4, magnet_holes=True)
    assert gf22.volume > 1000.0
    assert gf22.bounding_box().size.X == pytest.approx(83.5, abs=0.2)
    assert gf22.bounding_box().size.Y == pytest.approx(83.5, abs=0.2)

    # openGrid 2x2 tile & snaps
    tile = assembly_core.make_opengrid_tile(2, 2)
    assert tile.volume > 1000.0
    snap_flush = assembly_core.make_opengrid_snap("flush")
    assert snap_flush.bounding_box().size.Z == pytest.approx(6.2, abs=0.25)
    snap_hook = assembly_core.make_opengrid_snap("hook")
    assert snap_hook.volume > 100.0

    # Butterfly socket cutter exact neck width (8.40 mm at X=0 seam edge)
    sock = assembly_core.make_butterfly_socket_cutter(side="L", half_len=15.0, neck_w=8.4, head_w=14.4, depth=5.0)
    assert sock.volume > 0
    key = assembly_core.make_hidden_butterfly_key(half_len=15.0, neck_w=8.4, head_w=14.4, thickness=4.8)
    assert key.volume > 0

    # Internal thread solid core (previously returned empty core!)
    th_int = assembly_core.make_standard_thread(10.0, 1.5, 10.0, external=False)
    assert th_int.volume > 200.0

    # verify_assembly catches tiny 0.015 mm overlap!
    from build123d import Box, Pos
    a = Pos(0, 0, 10) * Box(20, 20, 20)
    b_hit = Pos(19.985, 0, 10) * Box(20, 20, 20)
    b_ok = Pos(20.30, 0, 10) * Box(20, 20, 20)

    rep_hit = assembly_core.verify_assembly({"a": a, "b": b_hit})
    assert rep_hit["passed"] is False
    assert len(rep_hit["collisions"]) == 1

    rep_ok = assembly_core.verify_assembly({"a": a, "b": b_ok})
    assert rep_ok["passed"] is True
    assert len(rep_ok["collisions"]) == 0


# ---------------------------------------------------------------------------
# 3. Calibration Suite, Cylinder Projector, Relief & Reverse Engineering
# ---------------------------------------------------------------------------

def test_calibration_coupon_projector_relief_and_cyrillic_cv2(tmp_path):
    # Calibration coupon builds watertight and passes DFM
    cal_dir = tmp_path / "cal_out"
    rep_cal = calibration_suite.generate_calibration_coupon(str(cal_dir), name="coupon", nozzle_mm=0.4)
    coupon_stl = Path(rep_cal["stl"])
    assert coupon_stl.exists()
    dfm_cal, _ = dfm_validator.run_dfm_audit(str(coupon_stl), nozzle_mm=0.4)
    assert dfm_cal["passed"] is True
    assert dfm_cal["is_watertight"] is True
    assert dfm_cal["topology"]["shell_count"] == 1

    # Cylinder projector 180-degree band preserves curved radial volume (not chord-collapsed!)
    r_base = 20.0
    band_w = math.pi * r_base  # 180 degrees
    band_poly = Polygon([(-band_w / 2.0, 0.0), (band_w / 2.0, 0.0), (band_w / 2.0, 6.0), (-band_w / 2.0, 6.0)])
    proj_mesh = cylinder_projector.project_polygons_to_cylinder(
        [band_poly],
        r_inner=r_base,
        height=2.0,
        z_center=10.0,
    )
    # Exact hollow half-annulus volume = 0.5 * pi * (22^2 - 20^2) * 6 = 791.7 mm^3
    assert proj_mesh.is_watertight is True
    assert proj_mesh.volume == pytest.approx(791.7, rel=0.06)

    # Relief generator stays <= 245k faces and watertight
    hmap = np.linspace(0, 255, 64 * 64, dtype=np.uint8).reshape(64, 64)
    hmap_png = tmp_path / "hmap.png"
    cv2.imwrite(str(hmap_png), hmap)
    rel_stl = tmp_path / "relief.stl"
    rep_rel = relief_generator.heightmap_to_printable_relief(str(hmap_png), str(rel_stl), width_mm=60.0)
    assert rel_stl.exists()
    assert rep_rel["is_watertight"] is True
    m_rel = trimesh.load(str(rel_stl), force="mesh")
    assert len(m_rel.faces) <= 245000

    # Reverse engineer Windows Cyrillic path read/write round-trip
    cyr_dir = tmp_path / "тест_кириллица"
    cyr_dir.mkdir(exist_ok=True)
    cyr_img = cyr_dir / "деталь.png"
    sample = np.full((32, 32, 3), 128, dtype=np.uint8)
    reverse_engineer._imwrite_unicode(cyr_img, sample)
    assert cyr_img.is_file()
    loaded = reverse_engineer._imread_unicode(cyr_img)
    assert loaded is not None and loaded.shape == (32, 32, 3)


# ---------------------------------------------------------------------------
# 4. Blender Mesh Tools (manifold3d fast-path, injection safety) & Visual QA
# ---------------------------------------------------------------------------

def test_manifold3d_surgical_heal_injection_safety_and_ext_validation(tmp_path):
    # Two overlapping boxes -> manifold3d surgical-heal must produce 1 watertight shell!
    b1 = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    b1.apply_translation([0.0, 0.0, 10.0])
    b2 = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    b2.apply_translation([10.0, 0.0, 10.0])
    combined = trimesh.util.concatenate([b1, b2])

    # Path with brace characters `{v2}` must work safely (zero f-string injection)
    brace_dir = tmp_path / "part_{v2}_test"
    brace_dir.mkdir()
    in_stl = brace_dir / "overlap_{1}.stl"
    out_stl = brace_dir / "healed_{1}.stl"
    combined.export(in_stl)

    res = blender_mesh_tools.surgical_heal(str(in_stl), str(out_stl), backend="manifold")
    assert out_stl.exists()
    assert "manifold3d" in res.lower()
    healed = trimesh.load(str(out_stl), force="mesh")
    assert healed.is_watertight is True
    assert len(healed.split(only_watertight=False)) == 1
    assert healed.volume == pytest.approx(12000.0, rel=0.02)

    # Unsupported extension must raise ValueError
    with pytest.raises(ValueError, match="Unsupported output extension"):
        blender_mesh_tools.surgical_heal(str(in_stl), str(tmp_path / "bad.glb"))


@pytest.mark.skipif(
    not Path(blender_mesh_tools.BLENDER_EXE).is_file(),
    reason="Blender 5.2 binary not installed on this machine",
)
def test_render_visual_qa_clean_output_and_no_temp_leaks(tmp_path):
    demo_stl = REPO_ROOT / "models" / "demo_p1s_mounting_bracket.stl"
    res = render_visual_qa.render_multiview(str(demo_stl), output_dir=str(tmp_path))
    sheet_p = Path(res["sheet_path"])
    assert sheet_p.is_file()
    img = cv2.imread(str(sheet_p))
    assert img is not None
    assert img.shape[1] == 2400 and img.shape[0] == 1200
    # No leftover individual tile PNGs
    leftovers = list(tmp_path.glob("*_v[1-6]_*.png"))
    assert leftovers == []
