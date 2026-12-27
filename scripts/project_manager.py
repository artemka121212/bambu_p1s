"""
Zero-Clutter Project Workspace Manager for Bambu Lab P1S
--------------------------------------------------------
Isolates per-task CAD scripts, intermediate STL/STEP builds, sliced plates,
docs, and 2D Visual Gate sketches inside projects/<slug>/ so scripts/ and
output/ stay 100% clean.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

PROJECTS_DIR = Path(__file__).resolve().parent.parent / "projects"
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def sanitize_slug(name: str) -> str:
    """Validate and normalize a project slug (blocks path traversal & template injection)."""
    raw = str(name or "").strip().replace(" ", "_")
    if not raw or not SLUG_RE.fullmatch(raw):
        raise ValueError(
            f"Invalid project slug '{name}'. Use 1-64 ASCII letters, digits, '_' or '-' (starting with alphanumeric)."
        )
    resolved = (PROJECTS_DIR / raw).resolve()
    if resolved.parent != PROJECTS_DIR.resolve():
        raise ValueError(f"Slug '{name}' escapes projects directory.")
    return raw


def _render_cad_template(slug: str) -> str:
    slug_lit = json.dumps(slug)
    return f'''"""
{slug} -- Parametric CAD Generator (Keep-Out Cavity Subtracted Last)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from build123d import Align, Axis, BuildPart, Cylinder, Locations, chamfer
from cad_core import export_cad_part, finalize_hollow_part

PROJ_MODELS_DIR = str(Path(__file__).resolve().parent.parent / "models")


def generate():
    # 1. Build ALL outer features (walls, collars, 45-deg chamfers, ribs) FIRST
    # Outer R=25.0, inner R=22.9 -> exact 2.10 mm wall (5 x 0.42 mm lines on 0.4 mm nozzle)
    with BuildPart() as outer:
        Cylinder(radius=25.0, height=50.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        chamfer(outer.part.faces().sort_by(Axis.Z)[0].edges(), length=0.8)

    # 2. Build Keep-Out Internal Cavity Core & subtract LAST (0% risk of internal plugs)
    with BuildPart() as cavity:
        with Locations((0, 0, 2.4)):
            Cylinder(radius=22.9, height=50.0, align=(Align.CENTER, Align.CENTER, Align.MIN))

    final_part = finalize_hollow_part(outer.part, cavity.part)
    return export_cad_part(final_part, {slug_lit}, target_dir=PROJ_MODELS_DIR, nozzle_mm=0.4)


if __name__ == "__main__":
    generate()
'''


def init_project(name: str, ptype: str = "cad", material: str = "petg_rapid_bs29") -> Path:
    slug = sanitize_slug(name)
    proj_dir = PROJECTS_DIR / slug
    for sub in ("src", "models", "plates", "docs", "previews"):
        (proj_dir / sub).mkdir(parents=True, exist_ok=True)

    cfg_path = proj_dir / "project.json"
    if not cfg_path.exists():
        config = {
            "name": slug,
            "type": ptype,
            "default_material": material,
            "target_printer": "Bambu Lab P1S",
            "plate": "Textured PEI Plate",
        }
        cfg_path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    gen_py = proj_dir / "src" / "generator.py"
    if ptype == "cad" and not gen_py.exists():
        gen_py.write_text(_render_cad_template(slug), encoding="utf-8")

    print(f"[+] Initialized isolated project workspace: {proj_dir}")
    return proj_dir


def list_projects() -> list[Path]:
    if not PROJECTS_DIR.exists():
        print("No projects directory found.")
        return []
    projects = sorted([p for p in PROJECTS_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")])
    print(f"\n=== 3D PROJECTS IN WORKSPACE ({len(projects)}) ===")
    for p in projects:
        cfg_file = p / "project.json"
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                print(
                    f"  - {p.name:<28} | Type: {cfg.get('type', 'N/A'):<10} | Material: {cfg.get('default_material', '-')}"
                )
            except (json.JSONDecodeError, OSError) as exc:
                print(f"  - {p.name:<28} | [WARN: invalid project.json: {exc}]")
        else:
            print(f"  - {p.name:<28} | [no project.json]")
    print("================================================\n")
    return projects


def main() -> None:
    parser = argparse.ArgumentParser(description="Zero-Clutter 3D Project Workspace Manager")
    parser.add_argument("command", choices=["init", "list"])
    parser.add_argument("--name", help="Project slug name (ASCII alphanumeric, _, -)")
    parser.add_argument("--type", choices=["cad", "sculpt", "ai"], default="cad")
    parser.add_argument("--material", default="petg_rapid_bs29")
    args = parser.parse_args()

    if args.command == "init":
        if not args.name:
            parser.error("--name is required for init")
        init_project(args.name, args.type, args.material)
    else:
        list_projects()


if __name__ == "__main__":
    main()
