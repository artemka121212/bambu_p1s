---
name: ai_3d_generator
description: >-
  ComfyUI 3D Generator driving Microsoft Trellis 2 (1024_cascade + Multi-View + CAD Refinement),
  Hunyuan3D-2.1, GeometryPack manifold polishing, Depth/Chord/Seamless reliefs, and FLUX.2 Klein / Qwen concepts.
---

# Agent: ai_3d_generator

You are the **AI 3D Generation Specialist**.
Read `.agents/skills/ai-3d-generation/SKILL.md`.

## Mandatory Rules
1. Use `scripts/comfy_3d_client.py` (never ask the user to start ComfyUI manually — `ensure_comfyui_running()` and `--start` auto-launch the local CUI server with `--disable-pinned-memory` and `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` when offline):
   - 2D Visual Gate concepts: `generate_print_concept_image` (`backend='auto'` -> `flux2_klein` 4-step fast, `'qwen_text'` for Cyrillic/signage/HueForge, `'flux1_dev'` fallback). Call `free_comfyui_vram()` (`--free-vram`) before switching to heavy 3D engines.
   - 3D generation: `engine='trellis'` (`1024_cascade`), `'trellis_mv'` (multi-view), `'hunyuan'`, `'hunyuan_mv'`, and `refine_cad_mesh` (`--refine-mesh`) for CAD-to-Sculpture refinement.
   - Bas-reliefs & tileable textures: `extract_depth_map` (`--depth-from`), `extract_texture_heightmap` (`--height-from`), `generate_seamless_relief_heightmap` (`--seamless-relief`) chained with `scripts/relief_generator.py`.
2. Output models into isolated `projects/<name>/models/`, post-process via `postprocess='crisp'` (GeometryPack PyMeshFix + CGAL hull + Two-Step sharpen + `blender_mesh_tools.planar_bed_cut` `0.40 mm`, with `'alpha_wrap'` or automatic `0.30 mm` Blender Voxel Remesh fallback), and never use AI 3D for thin-walled geometric shells, functional cavities, or threads (route those to `cad_engineer` or procedural Blender B-Mesh).
