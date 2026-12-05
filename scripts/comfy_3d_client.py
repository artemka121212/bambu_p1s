"""
ComfyUI 3D Multi-Engine Client (Trellis 2 + Hunyuan3D-2.1 + Flux Print-Concept)
---------------------------------------------------------------------------------
Coordinates local AI 3D generation on RTX 5070 Ti (16 GB VRAM, Blackwell sm_120):
1. Microsoft TRELLIS 2 ('trellis'): 1024_cascade default (low_vram=False, attn_backend='auto'
   -> SageAttention when installed) + CuMesh GPU hole-filling & 200k face simplification.
2. Tencent Hunyuan3D 2.1 ('hunyuan'): API-format geometry-only pipeline (no 4K texture bloat),
   automatically falling back to Hunyuan3D 2.0 if v2.1 weights are absent, plus multi-view
   reconstruction ('hunyuan_mv').
3. 2D Print-Friendly Concept Generator ('generate_print_concept_image'): uses Flux.1 Dev FP8
   with FDM-safe sculptural prompting for Principle #1 (2D Visual Gate First).

Automatically stages input images into ComfyUI's input directory, post-processes raw AI meshes
via Blender Voxel Remesh + <=250k decimation + planar bed cut, and runs dfm_validator.py.
"""

import argparse
import json
import os
import shutil
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

from dfm_validator import run_dfm_audit

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188")
ROOT_DIR = Path(__file__).resolve().parent.parent
SKILL_WORKFLOWS_DIR = ROOT_DIR / ".agents" / "skills" / "ai-3d-generation" / "resources" / "workflows"
LEGACY_WORKFLOWS_DIR = ROOT_DIR / "workflows"
WORKFLOWS_DIR = SKILL_WORKFLOWS_DIR if SKILL_WORKFLOWS_DIR.exists() else LEGACY_WORKFLOWS_DIR

COMFY_INPUT_DIRS = [
    Path(r"D:\Comfy-Desktop\ComfyUI-Shared\input"),
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\CUI\ComfyUI\input"),
]
COMFY_OUTPUT_DIRS = [
    Path(r"D:\Comfy-Desktop\ComfyUI-Shared\output"),
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\CUI\ComfyUI\output"),
    ROOT_DIR / "output",
]
SHARED_DIFFUSION_DIR = Path(r"D:\Comfy-Desktop\ComfyUI-Shared\models\diffusion_models")

PRINT_CONCEPT_SUFFIX = (
    "3D printable solid miniature sculpture, orthographic three-quarter view, "
    "sturdy thick connected anatomy and joints, integrated solid flat pedestal plinth base, "
    "matte grey clay surface, clean solid pure white background, studio diffused lighting, "
    "no floating parts, no thin fragile wires, no transparent glass"
)


def is_comfyui_alive() -> bool:
    try:
        req = urllib.request.Request(f"{COMFYUI_URL}/system_stats")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def _stage_input_image(image_path: str) -> str:
    """Ensures image_path exists inside ComfyUI's LoadImage input directory."""
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Input image not found: {src}")
    for inp_dir in COMFY_INPUT_DIRS:
        if inp_dir.exists():
            dst = inp_dir / src.name
            if dst.resolve() != src:
                shutil.copy2(src, dst)
            return src.name
    return src.name


def submit_workflow(workflow_api: dict, client_id: str = None):
    if client_id is None:
        client_id = str(uuid.uuid4())
    payload = json.dumps({"prompt": workflow_api, "client_id": client_id}).encode("utf-8")
    req = urllib.request.Request(
        f"{COMFYUI_URL}/prompt",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res.get("prompt_id"), client_id
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8")
        raise RuntimeError(f"ComfyUI HTTP {e.code}: {err_body}")


def wait_for_prompt(prompt_id: str, timeout_s: int = 900, poll_interval_s: float = 2.0) -> dict:
    start_time = time.time()
    print(f"[*] Polling ComfyUI for prompt {prompt_id}...")
    while time.time() - start_time < timeout_s:
        try:
            req = urllib.request.Request(f"{COMFYUI_URL}/history/{prompt_id}")
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if prompt_id in data:
                    item = data[prompt_id]
                    status = item.get("status", {})
                    if status.get("completed", False):
                        return item
                    if status.get("status_str") == "error":
                        raise RuntimeError(f"Workflow execution failed: {status.get('messages')}")
        except urllib.error.URLError:
            pass
        time.sleep(poll_interval_s)
    raise TimeoutError(f"Workflow {prompt_id} timed out after {timeout_s}s")


def build_trellis_workflow(
    image_filename: str,
    output_name: str,
    resolution: str = "1024_cascade",
    low_vram: bool = False,
) -> dict:
    """Valid ComfyUI /prompt API workflow for TRELLIS.2 (1024_cascade default on 16GB 5070 Ti)."""
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "2": {"class_type": "Trellis2RemoveBackground", "inputs": {"image": ["1", 0], "low_vram": low_vram}},
        "3": {
            "class_type": "LoadTrellis2Models",
            "inputs": {"resolution": resolution, "precision": "auto", "attn_backend": "auto"},
        },
        "4": {
            "class_type": "Trellis2GetConditioning",
            "inputs": {
                "model_config": ["3", 0],
                "image": ["2", 0],
                "mask": ["2", 1],
                "background_color": "black",
            },
        },
        "5": {
            "class_type": "Trellis2ImageToShape",
            "inputs": {
                "model_config": ["3", 0],
                "conditioning": ["4", 0],
                "seed": int(time.time()) % 2147483647,
                "ss_guidance_strength": 6.5,
                "ss_guidance_rescale": 0.05,
                "ss_sampling_steps": 12,
                "shape_guidance_strength": 6.5,
                "shape_guidance_rescale": 0.05,
                "shape_sampling_steps": 12,
                "max_tokens": 49152,
            },
        },
        "6": {
            "class_type": "Trellis2ShapeToMesh",
            "inputs": {
                "trimesh": ["5", 0],
                "target_face_count": 200000,
                "fill_holes": True,
                "fill_holes_perimeter": 0.03,
            },
        },
        "7": {
            "class_type": "GeomPackSaveMesh",
            "inputs": {"trimesh": ["6", 0], "file_path": f"{output_name}_raw.stl", "format": "stl"},
        },
    }


def build_hunyuan21_workflow(
    image_filename: str,
    output_name: str,
    steps: int = 30,
    octree_resolution: int = 384,
) -> dict:
    """
    Valid ComfyUI /prompt API workflow for Hunyuan3D-2.1 (geometry-only for fast 3D printing).
    Falls back to Hunyuan3D-2.0 DiT if hunyuan_3d_v2.1.safetensors is not on disk.
    """
    has_v21 = (SHARED_DIFFUSION_DIR / "hunyuan_3d_v2.1.safetensors").exists()
    if has_v21:
        return {
            "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
            "2": {
                "class_type": "Hy3D_2_1SimpleMeshGen",
                "inputs": {
                    "model": "hunyuan_3d_v2.1.safetensors",
                    "image": ["1", 0],
                    "steps": steps,
                    "guidance_scale": 5.0,
                    "octree_resolution": octree_resolution,
                },
            },
            "3": {
                "class_type": "Hy3DPostprocessMesh",
                "inputs": {
                    "trimesh": ["2", 0],
                    "remove_floaters": True,
                    "remove_degenerate_faces": True,
                    "reduce_faces": True,
                    "max_facenum": 200000,
                    "smooth_normals": False,
                },
            },
            "4": {
                "class_type": "Hy3DExportMesh",
                "inputs": {
                    "trimesh": ["3", 0],
                    "filename_prefix": f"{output_name}_raw",
                    "file_format": "stl",
                    "save_file": True,
                },
            },
        }

    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "2": {
            "class_type": "Hy3DModelLoader",
            "inputs": {
                "model": r"hy3dgen\hunyuan3d-dit-v2-0-fp16.safetensors",
                "attention_mode": "sageattn",
                "cublas_ops": False,
            },
        },
        "3": {
            "class_type": "Hy3DGenerateMesh",
            "inputs": {
                "pipeline": ["2", 0],
                "image": ["1", 0],
                "guidance_scale": 5.5,
                "steps": steps,
                "seed": int(time.time()) % 2147483647,
                "scheduler": "FlowMatchEulerDiscreteScheduler",
                "force_offload": True,
            },
        },
        "4": {
            "class_type": "Hy3DVAEDecode",
            "inputs": {
                "vae": ["2", 1],
                "latents": ["3", 0],
                "box_v": 1.01,
                "octree_resolution": octree_resolution,
                "num_chunks": 8000,
                "mc_level": 0.0,
                "mc_algo": "mc",
                "enable_flash_vdm": True,
                "force_offload": True,
            },
        },
        "5": {
            "class_type": "Hy3DPostprocessMesh",
            "inputs": {
                "trimesh": ["4", 0],
                "remove_floaters": True,
                "remove_degenerate_faces": True,
                "reduce_faces": True,
                "max_facenum": 200000,
                "smooth_normals": False,
            },
        },
        "6": {
            "class_type": "Hy3DExportMesh",
            "inputs": {
                "trimesh": ["5", 0],
                "filename_prefix": f"{output_name}_raw",
                "file_format": "stl",
                "save_file": True,
            },
        },
    }


def build_hunyuan_multiview_workflow(
    front_img: str,
    left_img: str = None,
    right_img: str = None,
    back_img: str = None,
    output_name: str = "hy3d_mv",
    steps: int = 30,
    octree_resolution: int = 384,
) -> dict:
    """API-format Hunyuan3D multi-view reconstruction workflow."""
    wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": front_img}},
        "2": {
            "class_type": "Hy3DModelLoader",
            "inputs": {
                "model": "hunyuan3d-dit-v2-0-fp16.safetensors",
                "attention_mode": "sageattn",
                "cublas_ops": False,
            },
        },
    }
    mv_inputs = {
        "pipeline": ["2", 0],
        "front": ["1", 0],
        "guidance_scale": 5.5,
        "steps": steps,
        "seed": int(time.time()) % 2147483647,
        "scheduler": "FlowMatchEulerDiscreteScheduler",
    }
    node_idx = 10
    for tag, fname in (("left", left_img), ("right", right_img), ("back", back_img)):
        if fname:
            nid = str(node_idx)
            node_idx += 1
            wf[nid] = {"class_type": "LoadImage", "inputs": {"image": fname}}
            mv_inputs[tag] = [nid, 0]

    wf["3"] = {"class_type": "Hy3DGenerateMeshMultiView", "inputs": mv_inputs}
    wf["4"] = {
        "class_type": "Hy3DVAEDecode",
        "inputs": {
            "vae": ["2", 1],
            "latents": ["3", 0],
            "box_v": 1.01,
            "octree_resolution": octree_resolution,
            "num_chunks": 8000,
            "mc_level": 0.0,
            "mc_algo": "mc",
            "enable_flash_vdm": True,
            "force_offload": True,
        },
    }
    wf["5"] = {
        "class_type": "Hy3DPostprocessMesh",
        "inputs": {
            "trimesh": ["4", 0],
            "remove_floaters": True,
            "remove_degenerate_faces": True,
            "reduce_faces": True,
            "max_facenum": 200000,
            "smooth_normals": False,
        },
    }
    wf["6"] = {
        "class_type": "Hy3DExportMesh",
        "inputs": {
            "trimesh": ["5", 0],
            "filename_prefix": f"{output_name}_raw",
            "file_format": "stl",
            "save_file": True,
        },
    }
    return wf


def build_print_concept_workflow(
    prompt: str,
    output_prefix: str = "print_concept",
    width: int = 1024,
    height: int = 1024,
    steps: int = 20,
    seed: int = None,
) -> dict:
    """Builds a Flux.1-Dev FP8 concept-art workflow tuned for watertight FDM 3D conversion."""
    full_prompt = f"{prompt.strip()}, {PRINT_CONCEPT_SUFFIX}"
    use_seed = int(seed if seed is not None else time.time()) % 2147483647
    return {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "flux1-dev-fp8-e4m3fn.safetensors", "weight_dtype": "fp8_e4m3fn"},
        },
        "2": {
            "class_type": "DualCLIPLoader",
            "inputs": {
                "clip_name1": "clip_l.safetensors",
                "clip_name2": "t5xxl_fp8_e4m3fn.safetensors",
                "type": "flux",
            },
        },
        "3": {
            "class_type": "CLIPTextEncodeFlux",
            "inputs": {"clip": ["2", 0], "clip_l": full_prompt, "t5xxl": full_prompt, "guidance": 3.5},
        },
        "4": {
            "class_type": "CLIPTextEncodeFlux",
            "inputs": {"clip": ["2", 0], "clip_l": "", "t5xxl": "", "guidance": 3.5},
        },
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": "flux_ae.safetensors"}},
        "6": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["3", 0],
                "negative": ["4", 0],
                "latent_image": ["6", 0],
                "seed": use_seed,
                "steps": steps,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["5", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": output_prefix}},
    }


def generate_print_concept_image(prompt: str, output_png: str = None, steps: int = 20) -> str:
    """Generates an FDM-friendly 2D concept image via Flux.1-Dev FP8 for the 2D Visual Gate."""
    if not is_comfyui_alive():
        raise ConnectionError(f"ComfyUI is not reachable at {COMFYUI_URL}.")
    prefix = f"concept_{int(time.time())}"
    wf = build_print_concept_workflow(prompt, output_prefix=prefix, steps=steps)
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)

    saved_img = None
    for out_node in item.get("outputs", {}).values():
        for im in out_node.get("images", []):
            fname = im.get("filename")
            sub = im.get("subfolder", "")
            for od in COMFY_OUTPUT_DIRS:
                cand = (od / sub / fname) if sub else (od / fname)
                if cand.exists():
                    saved_img = cand
                    break
            if saved_img:
                break

    if not saved_img:
        raise FileNotFoundError("Could not locate generated concept PNG in ComfyUI output directories.")

    if output_png:
        dst = Path(output_png).resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved_img, dst)
        return str(dst)
    return str(saved_img)


def _locate_generated_mesh(history_item: dict, model_name: str) -> Path:
    """Locates the exported mesh from ComfyUI history outputs or COMFY_OUTPUT_DIRS."""
    for out_node in history_item.get("outputs", {}).values():
        for key in ("text", "file_path", "glb_path"):
            vals = out_node.get(key)
            if isinstance(vals, list):
                for v in vals:
                    p = Path(str(v))
                    if p.is_absolute() and p.exists():
                        return p
                    for od in COMFY_OUTPUT_DIRS:
                        cand = od / p
                        if cand.exists():
                            return cand

    for od in COMFY_OUTPUT_DIRS:
        if not od.exists():
            continue
        for ext in [".stl", ".obj", ".glb"]:
            c = od / f"{model_name}_raw{ext}"
            if c.exists():
                return c
            matches = sorted(od.glob(f"{model_name}_raw*{ext}"), key=lambda x: x.stat().st_mtime, reverse=True)
            if matches:
                return matches[0]

    for od in COMFY_OUTPUT_DIRS:
        if od.exists():
            candidates = list(od.glob("*.stl")) + list(od.glob("*.obj"))
            if candidates:
                candidates.sort(key=lambda x: x.stat().st_mtime, reverse=True)
                return candidates[0]

    raise FileNotFoundError(f"Could not locate generated 3D mesh for {model_name}")


def generate_3d(
    image_path: str,
    model_name: str,
    engine: str = "trellis",
    resolution: str = "1024_cascade",
    target_dir: str = None,
    target_height_mm: float = 80.0,
    voxel_remesh_mm: float = 0.30,
    bed_cut_mm: float = 0.40,
    extra_views: dict = None,
) -> dict:
    if not is_comfyui_alive():
        raise ConnectionError(
            f"ComfyUI is not reachable at {COMFYUI_URL}. "
            "Start it via 'd:\\AI\\3d\\scripts\\start_comfyui.bat'."
        )

    if target_dir is None:
        target_dir = str(ROOT_DIR / "projects" / model_name / "models")

    image_name = _stage_input_image(image_path)
    print(f"[*] Dispatching 3D generation ({engine.upper()}, res={resolution}) for '{image_name}'...")

    if engine == "trellis":
        workflow = build_trellis_workflow(image_name, model_name, resolution=resolution, low_vram=False)
    elif engine == "hunyuan":
        workflow = build_hunyuan21_workflow(image_name, model_name)
    elif engine == "hunyuan_mv":
        ev = extra_views or {}
        workflow = build_hunyuan_multiview_workflow(
            front_img=image_name,
            left_img=_stage_input_image(ev["left"]) if ev.get("left") else None,
            right_img=_stage_input_image(ev["right"]) if ev.get("right") else None,
            back_img=_stage_input_image(ev["back"]) if ev.get("back") else None,
            output_name=model_name,
        )
    else:
        raise ValueError(f"Unknown engine: {engine}. Choose 'trellis', 'hunyuan', or 'hunyuan_mv'.")

    prompt_id, _ = submit_workflow(workflow)
    history_item = wait_for_prompt(prompt_id)
    raw_file = _locate_generated_mesh(history_item, model_name)

    os.makedirs(target_dir, exist_ok=True)
    scaled_tmp = os.path.join(target_dir, f"{model_name}_scaled_tmp.stl")
    out_stl = os.path.join(target_dir, f"{model_name}.stl")
    out_3mf = os.path.join(target_dir, f"{model_name}.3mf")

    import trimesh
    mesh = trimesh.load(str(raw_file), force="mesh")
    current_h = mesh.extents[2]
    if current_h > 0 and abs(current_h - target_height_mm) > 1.0:
        mesh.apply_scale(target_height_mm / current_h)
    mesh.export(scaled_tmp)

    from blender_mesh_tools import repair_and_remesh
    repair_and_remesh(scaled_tmp, out_stl, voxel_size=voxel_remesh_mm, bed_cut_mm=bed_cut_mm, max_faces=250000)
    Path(scaled_tmp).unlink(missing_ok=True)

    clean_m = trimesh.load(out_stl, force="mesh")
    clean_m.export(out_3mf)

    report, _ = run_dfm_audit(out_stl)
    return report


def main():
    parser = argparse.ArgumentParser(description="ComfyUI 3D Multi-Engine Client")
    parser.add_argument("--image", help="Optional concept image to convert to 3D", default=None)
    parser.add_argument("--name", help="Model/project name", default="ai_model")
    parser.add_argument("--engine", choices=["trellis", "hunyuan", "hunyuan_mv"], default="trellis")
    parser.add_argument("--resolution", choices=["512", "1024", "1024_cascade", "1536_cascade"], default="1024_cascade")
    parser.add_argument("--height", type=float, default=80.0, help="Target Z height in mm")
    args = parser.parse_args()

    if args.image:
        rep = generate_3d(args.image, args.name, engine=args.engine, resolution=args.resolution, target_height_mm=args.height)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return

    alive = is_comfyui_alive()
    has_v21 = (SHARED_DIFFUSION_DIR / "hunyuan_3d_v2.1.safetensors").exists()
    print("\n=== COMFYUI MULTI-ENGINE STATUS ===")
    print(f"URL:          {COMFYUI_URL}")
    print(f"Server:       {'ONLINE' if alive else 'OFFLINE (run start_comfyui.bat)'}")
    print(f"Hunyuan 2.1:  {'READY' if has_v21 else 'MISSING (fallback v2.0)'}")
    print(f"Workflows:    {WORKFLOWS_DIR} ({[p.name for p in WORKFLOWS_DIR.glob('*.json')]})")
    print("===================================\n")


if __name__ == "__main__":
    main()
