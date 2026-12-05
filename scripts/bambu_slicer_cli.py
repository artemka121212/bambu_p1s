"""
Bambu Studio Slicing & Packaging CLI Wrapper
--------------------------------------------
Delegates to bambu_project_builder.py while maintaining backwards-compatible CLI usage.
"""

import sys
from pathlib import Path
from bambu_project_builder import build_bambu_project


class BambuSlicerCLI:
    def package_3mf_project(self, input_file, output_3mf, preset_name="deeplee_pla_plus", infill=15, layer_height=0.20):
        out_name = Path(output_3mf).name
        res = build_bambu_project(
            input_files=[input_file],
            output_filename=out_name,
            material_name=preset_name,
            quality=f"{float(layer_height):.2f}"
        )
        return {
            "project_file": res["project_3mf"],
            "qa_sheet": res["qa_sheet"],
            "preset_used": res["material"],
            "layer_height_mm": layer_height,
            "est_weight_grams": res["weight_g"],
            "est_print_time_minutes": res["time_min"],
            "cli_slice_verified": res["slice_verification"].get("verified", False)
        }


def main():
    if len(sys.argv) < 3:
        print("Usage: python bambu_slicer_cli.py <input.stl/step/3mf> <output_project.3mf> [preset_name]")
        sys.exit(1)

    slicer = BambuSlicerCLI()
    res = slicer.package_3mf_project(
        sys.argv[1],
        sys.argv[2],
        sys.argv[3] if len(sys.argv) > 3 else "deeplee_pla_plus"
    )
    print("\n=== SLICING & PROJECT PACKAGING REPORT ===")
    for k, v in res.items():
        print(f"{k:26}: {v}")
    print("==========================================\n")


if __name__ == "__main__":
    main()
