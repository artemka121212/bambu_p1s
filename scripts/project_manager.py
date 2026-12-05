"""
Zero-Clutter Project Workspace Manager for Bambu Lab P1S
--------------------------------------------------------
Isolates per-task CAD scripts, intermediate STL builds, and 2D Visual Gate sketches
inside projects/<slug>/ so scripts/ and output/ stay 100% clean.
"""

import sys
import json
import argparse
from pathlib import Path

PROJECTS_DIR = Path(__file__).resolve().parent.parent / "projects"

CAD_HOLLOW_TEMPLATE = '''"""
{project_name} — Parametric CAD Generator (Keep-Out Cavity Subtracted Last)
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from build123d import *
from cad_core import export_cad_part, finalize_hollow_part, compensated_hole_radius

PROJ_MODELS_DIR = str(Path(__file__).resolve().parent.parent / "models")


def generate():
    # 1. Build ALL outer features (walls, collars, 45-deg chamfers, ribs) FIRST
    with BuildPart() as outer:
        Cylinder(radius=25.0, height=50.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        # Bottom 45-deg chamfer against elephant's foot
        chamfer(outer.part.faces().sort_by(Axis.Z)[0].edges(), length=0.8)

    # 2. Build Keep-Out Internal Cavity Core & subtract LAST (0% risk of internal plugs!)
    with BuildPart() as cavity:
        with Locations((0, 0, 2.4)):
            Cylinder(radius=22.6, height=50.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

    final_part = finalize_hollow_part(outer.part, cavity.part)
    return export_cad_part(final_part, "{project_name}", target_dir=PROJ_MODELS_DIR)


if __name__ == "__main__":
    generate()
'''


def init_project(name: str, ptype: str = "cad", material: str = "black_petg_hf_calibrated") -> Path:
    slug = name.strip().replace(" ", "_")
    proj_dir = PROJECTS_DIR / slug
    for sub in ["src", "models", "previews"]:
        (proj_dir / sub).mkdir(parents=True, exist_ok=True)

    cfg_path = proj_dir / "project.json"
    if not cfg_path.exists():
        config = {
            "name": slug,
            "type": ptype,
            "default_material": material,
            "target_printer": "Bambu Lab P1S",
            "plate": "Textured PEI Plate"
        }
        cfg_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")

    gen_py = proj_dir / "src" / "generator.py"
    if ptype == "cad" and not gen_py.exists():
        gen_py.write_text(CAD_HOLLOW_TEMPLATE.format(project_name=slug), encoding="utf-8")

    print(f"[+] Initialized isolated project workspace: {proj_dir}")
    return proj_dir


def list_projects():
    if not PROJECTS_DIR.exists():
        print("No projects directory found.")
        return []
    projects = sorted([p for p in PROJECTS_DIR.iterdir() if p.is_dir()])
    print(f"\n=== 3D PROJECTS IN WORKSPACE ({len(projects)}) ===")
    for p in projects:
        cfg_file = p / "project.json"
        if cfg_file.exists():
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            print(f"  • {p.name:<28} | Type: {cfg.get('type', 'N/A'):<10} | Material: {cfg.get('default_material', '-')}")
        else:
            print(f"  • {p.name:<28}")
    print("================================================\n")
    return projects


def main():
    parser = argparse.ArgumentParser(description="Zero-Clutter 3D Project Workspace Manager")
    parser.add_argument("command", choices=["init", "list"])
    parser.add_argument("--name", help="Project slug name")
    parser.add_argument("--type", choices=["cad", "sculpt", "ai"], default="cad")
    parser.add_argument("--material", default="black_petg_hf_calibrated")
    args = parser.parse_args()

    if args.command == "init":
        if not args.name:
            parser.error("--name is required for init")
        init_project(args.name, args.type, args.material)
    else:
        list_projects()


if __name__ == "__main__":
    main()
