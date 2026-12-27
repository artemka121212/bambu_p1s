"""
Zero-Dependency Setup Doctor & Onboarding Installer (Bambu Lab P1S 3D Agent)
----------------------------------------------------------------------------
Runs on bare Python 3.11+ standard library (zero pip packages required) so any
AI coding agent (Claude Code, Codex, Cursor, Antigravity, Gemini CLI) or human
can inspect prerequisites on turn 1, see exact OS install commands + optional
IDE/MCP plugins, and offer one-step setup right away.

Usage:
  python scripts/setup_doctor.py
  python scripts/setup_doctor.py --json
  python scripts/setup_doctor.py --install-python-env
  python scripts/setup_doctor.py --write-env
  python scripts/setup_doctor.py --install-missing-apps --confirm-install
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS_FILE = REPO_ROOT / "requirements.txt"
ENV_FILE = REPO_ROOT / ".env"

CORE_PYTHON_IMPORTS = (
    "build123d",
    "trimesh",
    "networkx",
    "lxml",
    "shapely",
    "manifold3d",
    "numpy",
    "scipy",
    "rtree",
    "matplotlib",
    "PIL",
    "cv2",
    "fpdf",
    "svgpathtools",
    "dotenv",
    "bd_warehouse",
    "pytest",
)

RECOMMENDED_PLUGINS = [
    {
        "id": "context7",
        "name": "Context7 MCP",
        "optional": True,
        "purpose": "Up-to-date build123d, OpenCASCADE, and Blender Python API documentation lookup for AI agents.",
        "url": "https://github.com/upstash/context7",
    },
    {
        "id": "blender-mcp",
        "name": "Blender MCP",
        "optional": True,
        "purpose": "Optional interactive Blender viewport inspection/editing (not required for headless QA renders or surgical-heal).",
        "url": "https://github.com/ahujasid/blender-mcp",
    },
    {
        "id": "cad-viewer",
        "name": "CAD / 3D Viewer Extension (VS Code / IDE)",
        "optional": True,
        "purpose": "Optional inline preview of generated .stl / .step / .3mf files directly inside your editor.",
        "url": "https://marketplace.visualstudio.com/",
    },
]


def _read_env_file(env_path: Path = ENV_FILE) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not env_path.is_file():
        return vals
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def _get_os_family() -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "windows"
    if sys_name == "darwin":
        return "macos"
    return "linux"


def _venv_python_path(repo_root: Path = REPO_ROOT) -> Path:
    if os.name == "nt":
        return repo_root / ".venv" / "Scripts" / "python.exe"
    return repo_root / ".venv" / "bin" / "python"


def _find_binary(
    env_var: str,
    env_vals: dict[str, str],
    which_names: list[str],
    candidate_globs: list[str],
) -> str | None:
    override = os.environ.get(env_var) or env_vals.get(env_var)
    if override and Path(override).is_file():
        return str(Path(override))
    for name in which_names:
        found = shutil.which(name)
        if found:
            return found
    for pattern in candidate_globs:
        matches = sorted(glob.glob(pattern), reverse=True)
        for m in matches:
            if Path(m).is_file():
                return str(Path(m))
    return None


def _probe_version(binary_path: str, args: list[str], timeout: float = 8.0) -> str | None:
    try:
        r = subprocess.run(
            [binary_path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (r.stdout or r.stderr or "").strip().splitlines()
        return out[0].strip() if out else None
    except Exception:
        return None


def _detect_apps(os_family: str, env_vals: dict[str, str]) -> dict[str, dict]:
    if os_family == "windows":
        blender_globs = [
            r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
            r"C:\Program Files\Blender Foundation\Blender\blender.exe",
        ]
        bambu_globs = [
            r"C:\Program Files\Bambu Studio\bambu-studio.exe",
        ]
        orca_globs = [
            r"C:\Program Files\OrcaSlicer\orca-slicer.exe",
        ]
        pkg_mgr = "winget" if shutil.which("winget") else None
    elif os_family == "macos":
        blender_globs = ["/Applications/Blender.app/Contents/MacOS/Blender"]
        bambu_globs = ["/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"]
        orca_globs = ["/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"]
        pkg_mgr = "brew" if shutil.which("brew") else None
    else:
        blender_globs = ["/usr/bin/blender", "/snap/bin/blender"]
        bambu_globs = ["/usr/bin/bambu-studio", "/usr/local/bin/bambu-studio"]
        orca_globs = ["/usr/bin/orca-slicer", "/usr/local/bin/orca-slicer"]
        pkg_mgr = "flatpak" if shutil.which("flatpak") else ("apt" if shutil.which("apt-get") else None)

    git_path = shutil.which("git")
    blender_path = _find_binary("BLENDER_EXE", env_vals, ["blender", "blender.exe"], blender_globs)
    bambu_path = _find_binary("BAMBU_STUDIO_EXE", env_vals, ["bambu-studio", "bambu-studio.exe", "BambuStudio"], bambu_globs)
    orca_path = _find_binary("ORCA_SLICER_EXE", env_vals, ["orca-slicer", "orca-slicer.exe", "OrcaSlicer"], orca_globs)

    install_hints = {
        "windows": {
            "git": {
                "cmd": ["winget", "install", "--id", "Git.Git", "-e", "--source", "winget"],
                "display": "winget install --id Git.Git -e --source winget",
                "url": "https://git-scm.com/download/win",
            },
            "bambu_studio": {
                "cmd": ["winget", "install", "--id", "Bambulab.Bambustudio", "-e", "--source", "winget"],
                "display": "winget install --id Bambulab.Bambustudio -e --source winget",
                "url": "https://bambulab.com/en/download/studio",
            },
            "blender": {
                "cmd": ["winget", "install", "--id", "BlenderFoundation.Blender", "-e", "--source", "winget"],
                "display": "winget install --id BlenderFoundation.Blender -e --source winget",
                "url": "https://www.blender.org/download/",
            },
            "orca_slicer": {
                "cmd": ["winget", "install", "--id", "SoftFever.OrcaSlicer", "-e", "--source", "winget"],
                "display": "winget install --id SoftFever.OrcaSlicer -e --source winget",
                "url": "https://github.com/SoftFever/OrcaSlicer/releases",
            },
        },
        "macos": {
            "git": {
                "cmd": ["xcode-select", "--install"],
                "display": "xcode-select --install",
                "url": "https://git-scm.com/download/mac",
            },
            "bambu_studio": {
                "cmd": ["brew", "install", "--cask", "bambu-studio"],
                "display": "brew install --cask bambu-studio",
                "url": "https://bambulab.com/en/download/studio",
            },
            "blender": {
                "cmd": ["brew", "install", "--cask", "blender"],
                "display": "brew install --cask blender",
                "url": "https://www.blender.org/download/",
            },
            "orca_slicer": {
                "cmd": ["brew", "install", "--cask", "orcaslicer"],
                "display": "brew install --cask orcaslicer",
                "url": "https://github.com/SoftFever/OrcaSlicer/releases",
            },
        },
        "linux": {
            "git": {
                "cmd": None,
                "display": "sudo apt-get install -y git",
                "url": "https://git-scm.com/download/linux",
            },
            "bambu_studio": {
                "cmd": None,
                "display": "flatpak install flathub com.bambulab.BambuStudio",
                "url": "https://github.com/bambulab/BambuStudio/releases",
            },
            "blender": {
                "cmd": None,
                "display": "sudo snap install blender --classic  # or download from blender.org",
                "url": "https://www.blender.org/download/",
            },
            "orca_slicer": {
                "cmd": None,
                "display": "Download OrcaSlicer AppImage from GitHub Releases",
                "url": "https://github.com/SoftFever/OrcaSlicer/releases",
            },
        },
    }[os_family]

    return {
        "package_manager": pkg_mgr,
        "git": {
            "name": "Git",
            "required": True,
            "installed": bool(git_path),
            "path": git_path,
            "version": _probe_version(git_path, ["--version"]) if git_path else None,
            "install_cmd": install_hints["git"]["display"],
            "install_argv": install_hints["git"]["cmd"],
            "url": install_hints["git"]["url"],
            "why": "Required to install bd-warehouse from GitHub in requirements.txt.",
        },
        "bambu_studio": {
            "name": "Bambu Studio (2.9.2+)",
            "required": True,
            "env_var": "BAMBU_STUDIO_EXE",
            "installed": bool(bambu_path),
            "path": bambu_path,
            "version": None,
            "install_cmd": install_hints["bambu_studio"]["display"],
            "install_argv": install_hints["bambu_studio"]["cmd"],
            "url": install_hints["bambu_studio"]["url"],
            "why": "Required for zero-warning P1S .3mf packaging and headless CLI --slice 0 verification.",
        },
        "blender": {
            "name": "Blender (5.2+)",
            "required": True,
            "env_var": "BLENDER_EXE",
            "installed": bool(blender_path),
            "path": blender_path,
            "version": _probe_version(blender_path, ["--version"]) if blender_path else None,
            "install_cmd": install_hints["blender"]["display"],
            "install_argv": install_hints["blender"]["cmd"],
            "url": install_hints["blender"]["url"],
            "why": "Required for 6-view Studio & Cavity QA sheets and Blender MANIFOLD/EXACT mesh fallback.",
        },
        "orca_slicer": {
            "name": "OrcaSlicer (2.5+)",
            "required": False,
            "env_var": "ORCA_SLICER_EXE",
            "installed": bool(orca_path),
            "path": orca_path,
            "version": None,
            "install_cmd": install_hints["orca_slicer"]["display"],
            "install_argv": install_hints["orca_slicer"]["cmd"],
            "url": install_hints["orca_slicer"]["url"],
            "why": "Optional alternative CLI slicer enabling --slicer orca --z-contouring (ZAA).",
        },
    }


def _probe_python_env(py_exe: Path) -> dict:
    probe_code = (
        "import importlib, importlib.metadata as im, json, sys; "
        f"mods={list(CORE_PYTHON_IMPORTS)!r}; "
        "missing=[]; "
        "\nfor m in mods:\n"
        " try:\n  importlib.import_module(m)\n"
        " except Exception:\n  missing.append(m)\n"
        "dists={d.metadata['Name'].lower(): d.version for d in im.distributions() if d.metadata.get('Name')}; "
        "dup_cv='opencv-python' in dists and 'opencv-python-headless' in dists; "
        "print(json.dumps({'version': '.'.join(map(str, sys.version_info[:3])), 'missing': missing, 'duplicate_opencv': dup_cv}))"
    )
    try:
        r = subprocess.run(
            [str(py_exe), "-c", probe_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    return {"version": None, "missing": list(CORE_PYTHON_IMPORTS), "duplicate_opencv": False}


def run_doctor(repo_root: Path = REPO_ROOT) -> dict:
    os_family = _get_os_family()
    env_vals = _read_env_file(repo_root / ".env")
    py_ver = sys.version_info[:3]
    py_ok = py_ver >= (3, 11, 0)

    venv_py = _venv_python_path(repo_root)
    venv_exists = venv_py.is_file()
    target_py = venv_py if venv_exists else Path(sys.executable)
    py_probe = _probe_python_env(target_py)

    apps = _detect_apps(os_family, env_vals)

    missing_required: list[str] = []
    if not py_ok:
        missing_required.append(f"Python >= 3.11 (currently {'.'.join(map(str, py_ver))})")
    if not venv_exists:
        missing_required.append("Isolated .venv virtual environment")
    if py_probe.get("missing"):
        missing_required.append(f"Python packages ({len(py_probe['missing'])} missing: {', '.join(py_probe['missing'][:6])})")
    for key in ("git", "bambu_studio", "blender"):
        if not apps[key]["installed"]:
            missing_required.append(apps[key]["name"])

    missing_optional: list[str] = []
    if not apps["orca_slicer"]["installed"]:
        missing_optional.append(apps["orca_slicer"]["name"])

    warnings: list[str] = []
    if py_probe.get("duplicate_opencv"):
        warnings.append("Both opencv-python and opencv-python-headless are installed; keep opencv-python-headless only in .venv.")

    ready = len(missing_required) == 0
    return {
        "os": os_family,
        "ready": ready,
        "python": {
            "current_executable": sys.executable,
            "current_version": ".".join(map(str, py_ver)),
            "version_ok": py_ok,
            "venv_exists": venv_exists,
            "venv_python": str(venv_py),
            "checked_executable": str(target_py),
            "missing_packages": py_probe.get("missing", []),
            "duplicate_opencv": bool(py_probe.get("duplicate_opencv", False)),
            "install_cmd": f"{Path(sys.executable).name} scripts/setup_doctor.py --install-python-env",
        },
        "apps": {k: apps[k] for k in ("git", "bambu_studio", "blender", "orca_slicer")},
        "package_manager": apps["package_manager"],
        "recommended_plugins": RECOMMENDED_PLUGINS,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "warnings": warnings,
        "next_step_prompt": (
            "All required tools and Python packages are installed and ready for Bambu Lab P1S."
            if ready
            else "Offer to install the missing required tools/packages right now, then run pytest -v to verify."
        ),
    }


def write_detected_env(report: dict, env_path: Path = ENV_FILE, force: bool = False) -> Path:
    """Writes or updates .env with detected BLENDER_EXE / BAMBU_STUDIO_EXE / ORCA_SLICER_EXE paths."""
    existing = _read_env_file(env_path)
    lines: list[str] = []
    if env_path.is_file() and not force:
        lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()

    updates: dict[str, str] = {}
    for app_key in ("blender", "bambu_studio", "orca_slicer"):
        info = report["apps"].get(app_key, {})
        env_var = info.get("env_var")
        bin_path = info.get("path")
        if env_var and bin_path and (force or not existing.get(env_var)):
            updates[env_var] = bin_path

    if not lines:
        lines = ["# Auto-detected local tool paths (generated by scripts/setup_doctor.py)"]

    present_keys = set()
    new_lines: list[str] = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}")
                present_keys.add(k)
                continue
        new_lines.append(line)

    for k, v in updates.items():
        if k not in present_keys:
            new_lines.append(f"{k}={v}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return env_path


def install_python_env(repo_root: Path = REPO_ROOT) -> dict:
    """Creates .venv (if absent), upgrades pip, installs requirements.txt, runs pip check, and writes .env."""
    if sys.version_info[:2] < (3, 11):
        raise RuntimeError(f"Python 3.11+ is required (found {platform.python_version()}).")
    req_file = repo_root / "requirements.txt"
    if not req_file.is_file():
        raise FileNotFoundError(f"requirements.txt not found at {req_file}")

    venv_dir = repo_root / ".venv"
    venv_py = _venv_python_path(repo_root)
    if not venv_py.is_file():
        print(f"[*] Creating isolated virtual environment at {venv_dir}...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

    print("[*] Upgrading pip inside .venv...")
    subprocess.run([str(venv_py), "-m", "pip", "install", "--upgrade", "pip"], check=True)

    print(f"[*] Installing dependencies from {req_file.name} into .venv...")
    subprocess.run([str(venv_py), "-m", "pip", "install", "-r", str(req_file)], check=True)

    print("[*] Verifying dependency consistency (pip check)...")
    subprocess.run([str(venv_py), "-m", "pip", "check"], check=True)

    rep = run_doctor(repo_root)
    env_p = write_detected_env(rep, env_path=repo_root / ".env")
    print(f"[+] Updated tool paths in {env_p}")
    return rep


def install_missing_apps(report: dict, include_optional: bool = False, confirmed: bool = False) -> dict:
    """Confirmation-gated OS package-manager installer (winget / brew) for missing desktop apps."""
    if not confirmed:
        raise PermissionError(
            "SAFETY GATE: Refusing to run OS package installers without --confirm-install after explicit user approval."
        )
    keys = ["git", "bambu_studio", "blender"] + (["orca_slicer"] if include_optional else [])
    results: dict[str, dict] = {}
    for k in keys:
        app = report["apps"][k]
        if app["installed"]:
            results[k] = {"status": "already_installed", "path": app["path"]}
            continue
        argv = app.get("install_argv")
        if not argv or not shutil.which(argv[0]):
            results[k] = {
                "status": "manual_required",
                "install_cmd": app["install_cmd"],
                "url": app["url"],
            }
            continue
        print(f"[*] Installing {app['name']} via: {' '.join(argv)}")
        r = subprocess.run(argv, check=False)
        results[k] = {"status": "installed" if r.returncode == 0 else "failed", "return_code": r.returncode}
    return results


def print_human_report(report: dict) -> None:
    print("\n=== BAMBU LAB P1S 3D AGENT - SETUP DOCTOR ===")
    py = report["python"]
    py_badge = "OK" if (py["version_ok"] and py["venv_exists"] and not py["missing_packages"]) else "ACTION NEEDED"
    print(f"OS:            {report['os']} (package manager: {report['package_manager'] or 'manual'})")
    print(
        f"Python:        {py['current_version']} | .venv={'YES' if py['venv_exists'] else 'NO'} "
        f"| missing_pkgs={len(py['missing_packages'])} [{py_badge}]"
    )
    if py["missing_packages"]:
        print(f"               Missing: {', '.join(py['missing_packages'])}")
        print(f"               Fix:     {py['install_cmd']}")

    print("\n--- Desktop Tools ---")
    for key in ("git", "bambu_studio", "blender", "orca_slicer"):
        app = report["apps"][key]
        req_tag = "REQUIRED" if app["required"] else "OPTIONAL"
        status = f"OK ({app['path']})" if app["installed"] else "MISSING"
        print(f"  [{req_tag:8s}] {app['name']:22s}: {status}")
        if not app["installed"]:
            print(f"             Why:     {app['why']}")
            print(f"             Install: {app['install_cmd']}")
            print(f"             URL:     {app['url']}")

    print("\n--- Optional Recommended IDE / AI Agent Plugins ---")
    for pl in report["recommended_plugins"]:
        print(f"  - {pl['name']}: {pl['purpose']}")
        print(f"    {pl['url']}")

    if report["warnings"]:
        print("\n--- Warnings ---")
        for w in report["warnings"]:
            print(f"  [!] {w}")

    print(f"\nOVERALL STATUS: {'READY' if report['ready'] else 'SETUP NEEDED'}")
    if not report["ready"]:
        print("Missing required items:")
        for item in report["missing_required"]:
            print(f"  - {item}")
        print("\nQuick automated setup:")
        print("  1) python scripts/setup_doctor.py --install-python-env")
        print("  2) Install missing desktop apps above (or pass --install-missing-apps --confirm-install)")
        print("  3) .venv/Scripts/python.exe -m pytest -v   # (or .venv/bin/python on macOS/Linux)")
    print("=============================================\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Setup Doctor & Onboarding Installer for Bambu Lab P1S 3D Agent")
    parser.add_argument("--json", action="store_true", help="Output structured JSON report for AI agents")
    parser.add_argument("--install-python-env", action="store_true", help="Create .venv, install requirements.txt, verify pip check, and write .env")
    parser.add_argument("--write-env", action="store_true", help="Write auto-detected Blender / Bambu Studio / OrcaSlicer paths to .env")
    parser.add_argument("--force-env", action="store_true", help="Overwrite existing tool path keys when writing .env")
    parser.add_argument("--install-missing-apps", action="store_true", help="Install missing desktop apps via winget/brew (requires --confirm-install)")
    parser.add_argument("--include-optional", action="store_true", help="Also install optional OrcaSlicer when using --install-missing-apps")
    parser.add_argument("--confirm-install", action="store_true", help="Explicit user confirmation flag required for OS app installation")
    args = parser.parse_args()

    if args.install_missing_apps:
        rep = run_doctor()
        app_res = install_missing_apps(rep, include_optional=args.include_optional, confirmed=args.confirm_install)
        rep = run_doctor()
        write_detected_env(rep, force=args.force_env)
        if args.json:
            print(json.dumps({"app_install": app_res, "doctor": rep}, indent=2, ensure_ascii=False))
        else:
            print(json.dumps(app_res, indent=2, ensure_ascii=False))
            print_human_report(rep)
        sys.exit(0 if rep["ready"] else 2)

    if args.install_python_env:
        rep = install_python_env()
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            print_human_report(rep)
        sys.exit(0 if rep["ready"] else 2)

    rep = run_doctor()
    if args.write_env:
        p = write_detected_env(rep, force=args.force_env)
        if not args.json:
            print(f"[+] Wrote detected tool paths to {p}")

    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print_human_report(rep)
    sys.exit(0 if rep["ready"] else 2)


if __name__ == "__main__":
    main()
