# CLAUDE.md — Bambu Lab P1S / X2D AI 3D Engineering & Slicing Agent

Read and follow [`AGENTS.md`](AGENTS.md) and `.agents/rules/` for all CAD, DFM, Blender, and Bambu Studio slicing tasks.

## First-Run Onboarding (Run Immediately When Asked to Install or Set Up)

When the user asks you to install, set up, or configure this repository (or if `.venv`, **Blender**, or **Bambu Studio** is not yet ready):

1. Run the zero-dependency setup checker first (uses Python stdlib only):
   ```bash
   python scripts/setup_doctor.py --json
   ```
2. Show the user a crisp checklist of what is already installed vs. missing:
   - **Required:** Python `3.11+` + isolated `.venv` (`requirements.txt`), **Git**, **Bambu Studio `2.9.2+`**, and **Blender `5.2+`**.
   - **Optional (recommend clearly):** **OrcaSlicer `2.5+`** (for `--slicer orca --z-contouring`) and optional AI/IDE plugins (**Context7 MCP** for `build123d`/Blender API docs, **Blender MCP** for interactive GUI control, or a VS Code 3D viewer).
3. **Immediately offer to install the missing prerequisites right now** — wait for the user's confirmation before installing OS apps (`winget` / `brew`), then run:
   ```bash
   # Create .venv, install requirements.txt, run pip check, and auto-write .env tool paths:
   python scripts/setup_doctor.py --install-python-env

   # (After user confirms OS app installs on Windows/macOS):
   python scripts/setup_doctor.py --install-missing-apps --confirm-install
   ```
4. Finish setup by running `.venv/Scripts/python.exe -m pytest -v` (or `.venv/bin/python -m pytest -v` on macOS/Linux) to prove everything works end-to-end.
