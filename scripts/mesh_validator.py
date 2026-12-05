"""
3D Print Mesh Validator for Bambu Lab P1S (Backwards-Compatible Wrapper)
------------------------------------------------------------------------
Delegates to dfm_validator.py for full cavity, wall-thickness, topology,
and overhang diagnostics while preserving validate_mesh() and fix_grounding().
"""

import sys
import trimesh
from dfm_validator import (
    run_dfm_audit,
    print_dfm_report,
    BAMBU_MAX_X,
    BAMBU_MAX_Y,
    BAMBU_MAX_Z
)


def validate_mesh(file_path):
    """Backwards-compatible validation entry point enriched with DFM & cavity audit."""
    return run_dfm_audit(file_path)


def fix_grounding(file_path, output_path=None):
    """Align lowest Z vertex to 0 and center on XY plane."""
    mesh = trimesh.load(file_path, force="mesh")
    z_min = mesh.bounds[0][2]
    mesh.apply_translation([0, 0, -z_min])

    center_xy = (mesh.bounds[0][:2] + mesh.bounds[1][:2]) / 2.0
    mesh.apply_translation([-center_xy[0], -center_xy[1], 0])

    if output_path is None:
        output_path = file_path
    mesh.export(output_path)
    print(f"[+] Grounded & centered mesh saved to {output_path}")
    return output_path


def main():
    if len(sys.argv) < 2:
        print("Usage: python mesh_validator.py <model.stl/3mf> [--ground]")
        sys.exit(1)

    file_path = sys.argv[1]
    if "--ground" in sys.argv:
        fix_grounding(file_path)

    report, _ = validate_mesh(file_path)
    print_dfm_report(report)


if __name__ == "__main__":
    main()
