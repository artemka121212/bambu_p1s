---
name: ai-3d-generation
description: >-
  AI 3D mesh generation using local ComfyUI with Microsoft Trellis 2 (1024_cascade),
  Tencent Hunyuan3D 2.1, Hunyuan3D-Part semantic splitting, Flux.1 Print-Concept generation,
  and watertight heightmap/lithophane bas-reliefs. Use when generating organic figurines,
  artistic sculptures, multi-part AMS figures, or relief slabs.
---

# AI 3D Generation & Relief Skill (Trellis 2 + Hunyuan3D 2.1 + Part + Relief)

Connects to the local ComfyUI server (`COMFYUI_URL` in `.env`, default `http://127.0.0.1:8188`, accelerated with `triton-windows` + `SageAttention` on RTX 5070 Ti) via [comfy_3d_client.py](..\..\..\scripts\comfy_3d_client.py).

## When to Use AI 3D vs Parametric CAD / Procedural Blender
- **Use `ai-3d-generation`** ONLY for organic shapes: figurines, creatures, busts, ergonomic sculptures, and artistic reliefs.
- **NEVER use AI 3D for thin-walled containers, urns, cages, frames, enclosures, screw threads, snap-fits, or signage!** Image-to-3D shatters thin shells and introduces pinholes — build geometric parts analytically in `build123d` (`cad-modeling`) or procedural Blender B-Mesh (`open_e == 0`), or generate a solid sculpture first and subtract the analytic cavity last (`finalize_hollow_part`).

## Engines & Capabilities

1. **2D Print-Friendly Concept First (`generate_print_concept_image`)**:
   - Generates an orthographic 3/4 matte-clay concept PNG with thick limbs and an integral flat pedestal base for **2D Visual Gate** approval before 3D synthesis (using `FLUX.2 Klein 9B Q8_0`, `Krea 2 Turbo + Style Reference`, `Qwen-Image 2.1` for crisp Cyrillic/relief lettering, or `flux1-dev-fp8-e4m3fn.safetensors`).
   - **16 GB VRAM Switch Hygiene**: Clear ComfyUI VRAM (`clear_vram` / `/free`) after heavy 2D concept models before launching `Trellis 2 1024_cascade` or `Hunyuan3D 2.1`.
2. **Microsoft Trellis 2 (`engine='trellis'`, default `resolution='1024_cascade'`)**:
   - Crisp thin details, `low_vram=False`, `attn_backend='auto'` (`SageAttention`), CuMesh GPU hole-fill & `200k` simplify.
3. **Tencent Hunyuan3D 2.1 (`engine='hunyuan'`) & Multi-View (`engine='hunyuan_mv'`)**:
   - Fast geometry-only `Hy3D_2_1SimpleMeshGen` (`hunyuan_3d_v2.1.safetensors`) with zero slow 4K PBR baking bloat; automatic fallback to v2.0 or multi-view reconstruction.
4. **Multi-Part Semantic Splitting for Zero-Poop AMS (`ComfyUI-Hunyuan3D-Part`)**:
   - `P3-SAM` + `X-Part` nodes in ComfyUI split organic figures into separate watertight sub-parts so each color can be printed cleanly on its own object/plate.
5. **Watertight Bas-Relief, Lithophane & Multi-Color AMS Painting (`relief_generator.py`)**:
   - Converts any grayscale image / ComfyUI depth map into a closed `Z=0`-chamfered manifold STL, or generates HueForge-style Beer-Lambert TD multi-color AMS paintings with optical preview (`*_PAINTING_PREVIEW.png`) and automatic `--build-3mf` slicing:
   ```powershell
   python scripts\relief_generator.py "depth_map.png" --width 120 --base 1.68 --amp 2.4
   python scripts\relief_generator.py "poster.png" --ams-painting --width 120 --build-3mf "output\poster.3mf"
   ```

## Execution & Automatic Post-Processing
```powershell
python scripts\comfy_3d_client.py
python scripts\comfy_3d_client.py --image "concept.png" --name "dragon_statue" --engine trellis --resolution 1024_cascade --height 90
```
`generate_3d()` automatically stages the image into ComfyUI's `input` folder, saves into isolated `projects\<model_name>\models\`, heals raw AI meshes via Blender Voxel Remesh (`0.30 mm`, `<= 250k` faces) + `0.40 mm` planar bed cut, and runs `dfm_validator.py`.
