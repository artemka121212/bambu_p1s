---
name: ai-3d-generation
description: >-
  AI 3D mesh generation using local ComfyUI with Microsoft Trellis 2 (1024_cascade),
  Tencent Hunyuan3D 2.1, GeometryPack manifold polish, CAD-to-Sculpture refinement,
  Depth-Anything-V2 / Chord / Seamless-Tiles relief heightmaps, and FLUX.2 Klein / Qwen-Image 2.1
  concepts. Use when generating organic figurines, artistic sculptures, or relief slabs.
---

# AI 3D Generation & Relief Skill (Trellis 2 + Hunyuan3D 2.1 + GeometryPack + Reliefs)

Connects to the local ComfyUI server (`COMFYUI_URL` in `.env`, default `http://127.0.0.1:8188`, with optional `triton-windows` + `SageAttention` acceleration) via [comfy_3d_client.py](..\..\..\scripts\comfy_3d_client.py).

## Autonomous Server Startup
- `comfy_3d_client.py` automatically ensures ComfyUI is running (`ensure_comfyui_running()`): if `http://127.0.0.1:8188` is offline, it launches `COMFYUI_PYTHON` + `COMFYUI_DIR/main.py` (configured in git-ignored `.env`) in the background with `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` and waits for `/system_stats` HTTP 200.
- You can also explicitly boot or check readiness via `python scripts\comfy_3d_client.py --start` — **never ask the user to start ComfyUI manually**.

## When to Use AI 3D vs Parametric CAD / Procedural Blender
- **Use `ai-3d-generation`** ONLY for organic shapes: figurines, creatures, busts, ergonomic sculptures, and artistic reliefs.
- **NEVER use AI 3D for thin-walled containers, urns, cages, frames, enclosures, screw threads, snap-fits, or signage!** Image-to-3D shatters thin shells and introduces pinholes — build geometric parts analytically in `build123d` (`cad-modeling`) or procedural Blender B-Mesh (`open_e == 0`), or generate a solid sculpture first and subtract the analytic cavity last (`finalize_hollow_part`).

## Engines & Capabilities

1. **2D Print-Friendly Concept First (`generate_print_concept_image`, `--concept`)**:
   - Generates an orthographic 3/4 matte-clay concept PNG with thick limbs and an integral flat pedestal base for **2D Visual Gate** approval before 3D synthesis:
     - `backend='auto'` -> uses **`flux2_klein`** (4-step fast FLUX.2 Klein 9B + Distill LoRA + Qwen-3-8B) when assets are present, falling back to `flux1_dev`.
     - `backend='qwen_text'` -> uses **`Qwen-Image 2.1`** for crisp Cyrillic/signage lettering and HueForge poster art (`append_print_suffix=False`).
     - `backend='flux1_dev'` -> Flux.1 Dev FP8 (`20` steps).
   - **VRAM Switch Hygiene**: Call `free_comfyui_vram()` (`--free-vram`, `POST /free`) after heavy 2D concept models before launching `Trellis 2 1024_cascade` or `Hunyuan3D 2.1`.

2. **Microsoft Trellis 2 (`engine='trellis'` & `'trellis_mv'`, default `resolution='1024_cascade'`)**:
   - Crisp thin details, `low_vram=False`, `attn_backend='auto'` (`SageAttention`), CuMesh GPU hole-fill & `200k` simplify.
   - `engine='trellis_mv'` supports multi-view blending across up to 6 views (`front`, `back`, `left`, `right`, `top`, `bottom`).
   - **CAD-to-Sculpture (`refine_cad_mesh`, `--refine-mesh`)**: Encodes a dimensionally accurate CAD/Blender blockout (`Trellis2LoadMesh` -> `Trellis2EncodeMesh`) and refines organic surface detail guided by a 2D concept (`Trellis2RefineMesh`), preserving blockout Z height.

3. **Tencent Hunyuan3D 2.1 (`engine='hunyuan'`) & Multi-View (`engine='hunyuan_mv'`)**:
   - Fast geometry-only `Hy3D_2_1SimpleMeshGen` (`hunyuan_3d_v2.1.safetensors`) with zero slow 4K PBR baking bloat; automatic fallback to v2.0 or multi-view reconstruction.

4. **GeometryPack Crisp Polishing vs Voxel Fallback (`--postprocess`)**:
   - **`crisp` (default)**: `GeomPackFillHoles_PyMeshFix` -> `GeomPackRemeshSelfIntersections` (CGAL outer hull) -> `GeomPackSharpen_TwoStep` (preserves sharp armor/ornament creases for 0.4 mm P1S printing) -> `GeomPackDecimate_QuadricEdgeCollapse` (`200k` faces) -> non-destructive `blender_mesh_tools.py bed-cut` (`0.40 mm` planar bottom cut + `Z = 0` grounding).
   - **`alpha_wrap`**: CGAL watertight `GeomPackAlphaWrap` + `QuadricEdgeCollapse` + `bed-cut` for severely broken/non-manifold meshes.
   - **`voxel` (automatic fallback)**: Blender `0.30 mm` Voxel Remesh (`<= 250k` faces) + `0.40 mm` planar bed cut if GeometryPack errors or fails `is_watertight` / `topology.shell_count == 1`.

5. **Depth Maps, Chord Heightmaps & Seamless Tileable Reliefs (`relief_generator.py`)**:
   - **Depth-Anything-V2-Large (`--depth-from`, optional `--upscale` via `4x-UltraSharpV2`)**: Extracts clean relative depth maps from photos/artwork.
   - **Chord Material-to-Height (`--height-from`)**: Estimates surface normals via `Chord` and Poisson-integrates them into crisp bas-relief heightmaps (`ChordNormalToHeight`).
   - **Seamless Tileable Reliefs (`--seamless-relief`)**: Generates tileable patterns (`Universal-Seamless-Tiles` latent rolling + circular VAE) chained directly into `ChordNormalToHeight`, and converts straight to `Z=0`-chamfered manifold STL with `--to-stl`:
   ```powershell
   python scripts\comfy_3d_client.py --concept "stylized dragon miniature" --concept-backend flux2_klein
   python scripts\comfy_3d_client.py --free-vram
   python scripts\comfy_3d_client.py --image "concept.png" --name "dragon_statue" --engine trellis --postprocess crisp --height 90
   python scripts\comfy_3d_client.py --image "front.png" --back "back.png" --left "left.png" --right "right.png" --name "dragon_mv" --engine trellis_mv --height 90
   python scripts\comfy_3d_client.py --refine-mesh "cad_blockout.stl" --image "concept.png" --name "sculpted_housing"
   python scripts\comfy_3d_client.py --polish "raw_mesh.stl" --postprocess crisp
   python scripts\comfy_3d_client.py --depth-from "photo.png" --upscale --to-stl "projects\relief\models\photo_relief.stl" --width-mm 120
   python scripts\comfy_3d_client.py --seamless-relief "carved oak wood grain" --to-stl "projects\relief\models\oak_tile.stl" --width-mm 100
   python scripts\relief_generator.py "poster.png" --ams-painting --width 120 --build-3mf "output\poster.3mf"
   ```

6. **Multi-Part Semantic Splitting (`ComfyUI-Hunyuan3D-Part`) — Needs Setup**:
   - `P3-SAM` + `X-Part` nodes are installed in ComfyUI, but require materializing the `hunyuan3dpart-nodes` pixi environment (`install.py`) and downloading model weights into `models/hunyuan3d-part` before execution.
