"""
ComfyUI 3D Multi-Engine Client (Trellis 2 + Hunyuan3D-2.1 + GeometryPack + Reliefs + Flux/Qwen Concepts)
---------------------------------------------------------------------------------------------------------
Coordinates local or remote AI 3D generation & mesh prep on CUDA GPUs (16 GB+ VRAM recommended):
1. Microsoft TRELLIS 2 ('trellis', 'trellis_mv'): 1024_cascade default (low_vram=False,
   attn_backend='auto' -> SageAttention) + multi-view blending + CAD-to-Sculpture
   refinement ('refine_cad_mesh' via Trellis2EncodeMesh + Trellis2RefineMesh).
2. Tencent Hunyuan3D 2.1 ('hunyuan', 'hunyuan_mv'): geometry-only pipeline with v2.0 fallback.
3. ComfyUI-GeometryPack Mesh Polishing ('polish_mesh_geometrypack'): PyMeshFix hole-fill,
   CGAL self-intersection hull cleanup, Two-Step dihedral sharpening ('crisp') or CGAL
   Alpha Wrap ('alpha_wrap'), Quadric Edge Collapse decimation, plus non-destructive
   planar bed-cut ('blender_mesh_tools.planar_bed_cut') with automatic voxel fallback.
4. P1S Relief & Seamless Texture Heightmaps: Depth-Anything-V2-Large ('extract_depth_map',
   with optional 4x-UltraSharpV2 pre-upscale), Ubisoft Chord Poisson normal-to-height
   ('extract_texture_heightmap'), and Universal-Seamless-Tiles + Chord tileable reliefs
   ('generate_seamless_relief_heightmap').
5. 2D Print-Friendly Concept Generator ('generate_print_concept_image'): auto-selects
   FLUX.2 Klein 9B (4-step distilled), supports Qwen-Image 2.1 (text/logos/HueForge),
   and falls back to Flux.1 Dev FP8.
"""

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv
    ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

from dfm_validator import run_dfm_audit

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188").strip().rstrip("/")
ROOT_DIR = Path(__file__).resolve().parent.parent

COMFY_APP_DIR = Path(os.environ.get("COMFYUI_DIR", str(ROOT_DIR / "ComfyUI")))
COMFY_SHARED_DIR = Path(os.environ.get("COMFYUI_SHARED_DIR", str(COMFY_APP_DIR)))
COMFY_PYTHON_EXE = Path(os.environ.get("COMFYUI_PYTHON", sys.executable))

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _unique_paths(paths: list[Path]) -> list[Path]:
    seen = set()
    out = []
    for p in paths:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


COMFY_INPUT_DIRS = _unique_paths([
    COMFY_SHARED_DIR / "input",
    COMFY_APP_DIR / "input",
])
# Never include ROOT_DIR / "output" — prevents hijacking unrelated studio deliverables.
COMFY_OUTPUT_DIRS = _unique_paths([
    COMFY_SHARED_DIR / "output",
    COMFY_APP_DIR / "output",
])
SHARED_MODELS_DIR = COMFY_SHARED_DIR / "models"
SHARED_DIFFUSION_DIR = SHARED_MODELS_DIR / "diffusion_models"
CUI_NODES_DIR = COMFY_APP_DIR / "custom_nodes"
COMFY_STDOUT_LOG = COMFY_APP_DIR / "user" / "studio_server.stdout.log"
COMFY_STDERR_LOG = COMFY_APP_DIR / "user" / "studio_server.stderr.log"

PRINT_CONCEPT_SUFFIX = (
    "3D printable solid miniature sculpture, orthographic three-quarter view, "
    "sturdy thick connected anatomy and joints, integrated solid flat pedestal plinth base, "
    "matte grey clay surface, clean solid pure white background, studio diffused lighting, "
    "no floating parts, no thin fragile wires, no transparent glass"
)

SEAMLESS_RELIEF_SUFFIX = (
    "seamless orthographic top-down surface texture, even flat diffuse lighting, "
    "no perspective distortion, no shadows, clean architectural relief pattern"
)


def sanitize_model_name(name: str) -> str:
    """Validates model/project name to prevent path traversal or invalid filenames."""
    clean = str(name or "").strip()
    if not _SAFE_NAME_RE.match(clean):
        raise ValueError(
            f"Invalid model_name '{name}'. Must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,63}}$ "
            "(no spaces, slashes, or '..')."
        )
    return clean


def is_comfyui_alive() -> bool:
    try:
        req = urllib.request.Request(f"{COMFYUI_URL}/system_stats")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_node_schema(node_class: str, timeout_s: float = 3.0) -> dict | None:
    """Queries live ComfyUI /object_info/<node_class> schema; returns None if offline or absent."""
    try:
        req = urllib.request.Request(f"{COMFYUI_URL}/object_info/{node_class}")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and node_class in data:
                return data[node_class]
    except Exception:
        return None
    return None


def _resolve_node_class(candidates: tuple[str, ...]) -> tuple[str, dict | None]:
    """Picks the first candidate node class present on the live ComfyUI server (falls back to first candidate)."""
    for cls in candidates:
        schema = get_node_schema(cls)
        if schema is not None:
            return cls, schema
    return candidates[0], None


def ensure_comfyui_running(timeout_s: int = 90, auto_start: bool = True) -> dict:
    """Ensures ComfyUI is reachable; launches local CUI server in background if offline."""
    if is_comfyui_alive():
        return {"comfyui_ready": True, "already_running": True, "url": COMFYUI_URL}

    if not auto_start:
        raise ConnectionError(f"ComfyUI is not reachable at {COMFYUI_URL}.")

    parsed = urlparse(COMFYUI_URL)
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost"):
        raise ConnectionError(f"ComfyUI at {COMFYUI_URL} is not reachable and cannot be auto-started for non-local host.")
    port = parsed.port or 8188

    main_py = COMFY_APP_DIR / "main.py"
    if not COMFY_PYTHON_EXE.exists():
        raise FileNotFoundError(f"ComfyUI Python executable not found: {COMFY_PYTHON_EXE}")
    if not main_py.exists():
        raise FileNotFoundError(f"ComfyUI main.py not found: {main_py}")

    env = os.environ.copy()
    env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    cmd = [
        str(COMFY_PYTHON_EXE),
        "main.py",
        "--listen",
        "127.0.0.1",
        "--port",
        str(port),
        "--enable-manager",
        "--disable-pinned-memory",
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )

    COMFY_STDOUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    print(f"[*] ComfyUI offline at {COMFYUI_URL}; starting local server on port {port}...")
    out_f = open(COMFY_STDOUT_LOG, "ab")
    err_f = open(COMFY_STDERR_LOG, "ab")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(COMFY_APP_DIR),
            env=env,
            stdout=out_f,
            stderr=err_f,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    finally:
        out_f.close()
        err_f.close()

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if is_comfyui_alive():
            return {
                "comfyui_ready": True,
                "already_running": False,
                "pid": proc.pid,
                "url": COMFYUI_URL,
            }
        if proc.poll() is not None:
            raise RuntimeError(f"ComfyUI exited early with code {proc.returncode}; inspect {COMFY_STDERR_LOG}")
        time.sleep(1.5)

    raise TimeoutError(f"ComfyUI did not become ready at {COMFYUI_URL} within {timeout_s}s; inspect {COMFY_STDERR_LOG}")


def free_comfyui_vram() -> bool:
    """Requests ComfyUI to unload cached models and free GPU VRAM via POST /free."""
    payload = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
    req = urllib.request.Request(
        f"{COMFYUI_URL}/free",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def interrupt_comfyui() -> bool:
    """Sends POST /interrupt to cancel an active ComfyUI GPU job on timeout/abort."""
    req = urllib.request.Request(f"{COMFYUI_URL}/interrupt", data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _upload_image_http(src: Path) -> str:
    """Uploads an image to ComfyUI via POST /upload/image (multipart/form-data) for remote hosts."""
    boundary = f"----StudioBoundary{uuid.uuid4().hex}"
    ctype = mimetypes.guess_type(str(src))[0] or "application/octet-stream"
    file_bytes = src.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{src.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode("utf-8") + file_bytes + (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{COMFYUI_URL}/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        name = res.get("name") or src.name
        sub = res.get("subfolder")
        return f"{sub}/{name}" if sub else name


def _stage_input_image(image_path: str) -> str:
    """Ensures image_path exists inside ComfyUI's LoadImage input directory (or uploads via HTTP)."""
    src = Path(image_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Input image not found: {src}")
    for inp_dir in COMFY_INPUT_DIRS:
        if inp_dir.exists():
            dst = inp_dir / src.name
            if dst.resolve() != src:
                shutil.copy2(src, dst)
            return src.name
    return _upload_image_http(src)


def _stage_input_mesh(mesh_path: str) -> str:
    """Copies mesh_path into <comfy_input_dir>/3d/<filename> for GeomPackLoadMesh."""
    src = Path(mesh_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Input mesh not found: {src}")
    for inp_dir in COMFY_INPUT_DIRS:
        if inp_dir.exists():
            target_dir = inp_dir / "3d"
            target_dir.mkdir(parents=True, exist_ok=True)
            dst = target_dir / src.name
            if dst.resolve() != src:
                shutil.copy2(src, dst)
            return f"3d/{src.name}"
    raise FileNotFoundError(
        f"No local ComfyUI input directory found among {[str(d) for d in COMFY_INPUT_DIRS]} "
        f"to stage mesh '{src.name}'."
    )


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
        with urllib.request.urlopen(req, timeout=15) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res.get("prompt_id"), client_id
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ComfyUI HTTP {e.code}: {err_body}") from e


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
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, OSError, json.JSONDecodeError):
            pass
        time.sleep(poll_interval_s)

    interrupt_comfyui()
    raise TimeoutError(f"Workflow {prompt_id} timed out after {timeout_s}s (interrupt sent)")


def _download_comfy_image(filename: str, subfolder: str = "", img_type: str = "output") -> bytes:
    from urllib.parse import urlencode
    qs = urlencode({"filename": filename, "subfolder": subfolder, "type": img_type})
    req = urllib.request.Request(f"{COMFYUI_URL}/view?{qs}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def _extract_saved_image(history_item: dict, output_png: str = None) -> str:
    """Locates the first saved PNG from ComfyUI prompt history (local dir or /view fallback)."""
    saved_img = None
    remote_meta = None
    for out_node in history_item.get("outputs", {}).values():
        for im in out_node.get("images", []):
            fname = im.get("filename")
            sub = im.get("subfolder", "")
            img_type = im.get("type", "output")
            if not fname:
                continue
            remote_meta = (fname, sub, img_type)
            for od in COMFY_OUTPUT_DIRS:
                cand = (od / sub / fname) if sub else (od / fname)
                if cand.exists():
                    saved_img = cand
                    break
            if saved_img:
                break
        if saved_img:
            break

    if saved_img is None and remote_meta is not None:
        fname, sub, img_type = remote_meta
        raw = _download_comfy_image(fname, sub, img_type)
        dst = Path(output_png).resolve() if output_png else (ROOT_DIR / "work" / fname)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        return str(dst)

    if not saved_img:
        raise FileNotFoundError("Could not locate generated image in ComfyUI output directories.")

    if output_png:
        dst = Path(output_png).resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst != saved_img.resolve():
            shutil.copy2(saved_img, dst)
        return str(dst)
    return str(saved_img)


def _trellis_mesh_post_node(trimesh_ref: list, target_face_count: int = 200000) -> dict:
    """Resolves current Trellis 2 postprocess node class (Trellis2ProcessMesh vs Trellis2ShapeToMesh)."""
    cls, schema = _resolve_node_class(("Trellis2ShapeToMesh", "Trellis2ProcessMesh"))
    if cls == "Trellis2ProcessMesh":
        # Adapt inputs from live schema if available
        req_keys = set((schema or {}).get("input", {}).get("required", {}).keys())
        opt_keys = set((schema or {}).get("input", {}).get("optional", {}).keys())
        all_keys = req_keys | opt_keys
        in_key = "mesh" if "mesh" in all_keys else "trimesh"
        inputs = {in_key: trimesh_ref}
        if "target_face_count" in all_keys:
            inputs["target_face_count"] = target_face_count
        if "fill_holes" in all_keys:
            inputs["fill_holes"] = True
        if "fill_holes_perimeter" in all_keys:
            inputs["fill_holes_perimeter"] = 0.03
        return {"class_type": cls, "inputs": inputs}
    return {
        "class_type": "Trellis2ShapeToMesh",
        "inputs": {
            "trimesh": trimesh_ref,
            "target_face_count": target_face_count,
            "fill_holes": True,
            "fill_holes_perimeter": 0.03,
        },
    }


def build_trellis_workflow(
    image_filename: str,
    output_name: str,
    resolution: str = "1024_cascade",
    low_vram: bool = False,
) -> dict:
    """Valid ComfyUI /prompt API workflow for TRELLIS.2 (1024_cascade default on 16 GB+ VRAM GPUs)."""
    output_name = sanitize_model_name(output_name)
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
        "6": _trellis_mesh_post_node(["5", 0], target_face_count=200000),
        "7": {
            "class_type": "GeomPackSaveMesh",
            "inputs": {"trimesh": ["6", 0], "file_path": f"{output_name}_raw.stl", "format": "stl"},
        },
    }


def build_trellis_multiview_workflow(
    front_img: str,
    back_img: str = None,
    left_img: str = None,
    right_img: str = None,
    top_img: str = None,
    bottom_img: str = None,
    output_name: str = "trellis_mv",
    resolution: str = "1024_cascade",
    low_vram: bool = False,
) -> dict:
    """API-format TRELLIS.2 Multi-View Shape workflow (up to 6 views)."""
    output_name = sanitize_model_name(output_name)
    wf = {
        "1": {
            "class_type": "LoadTrellis2Models",
            "inputs": {"resolution": resolution, "precision": "auto", "attn_backend": "auto"},
        },
    }
    mv_inputs = {
        "model_config": ["1", 0],
        "seed": int(time.time()) % 2147483647,
        "ss_guidance_strength": 6.5,
        "ss_guidance_rescale": 0.05,
        "ss_sampling_steps": 12,
        "shape_guidance_strength": 6.5,
        "shape_guidance_rescale": 0.05,
        "shape_sampling_steps": 12,
        "max_tokens": 49152,
        "front_axis": "z",
        "blend_temperature": 2.0,
        "background_color": "black",
    }

    node_idx = 10
    views = (
        ("front", front_img),
        ("back", back_img),
        ("left", left_img),
        ("right", right_img),
        ("top", top_img),
        ("bottom", bottom_img),
    )
    for tag, fname in views:
        if not fname:
            continue
        img_id = str(node_idx)
        rm_id = str(node_idx + 1)
        node_idx += 2
        wf[img_id] = {"class_type": "LoadImage", "inputs": {"image": fname}}
        wf[rm_id] = {"class_type": "Trellis2RemoveBackground", "inputs": {"image": [img_id, 0], "low_vram": low_vram}}
        mv_inputs[f"{tag}_image"] = [rm_id, 0]
        mv_inputs[f"{tag}_mask"] = [rm_id, 1]

    wf["2"] = {"class_type": "Trellis2MultiViewImageToShape", "inputs": mv_inputs}
    wf["3"] = _trellis_mesh_post_node(["2", 0], target_face_count=200000)
    wf["4"] = {
        "class_type": "GeomPackSaveMesh",
        "inputs": {"trimesh": ["3", 0], "file_path": f"{output_name}_raw.stl", "format": "stl"},
    }
    return wf


def build_trellis_refine_workflow(
    mesh_abs_path: str,
    image_filename: str,
    output_name: str,
    resolution: str = "1024_cascade",
    encode_resolution: int = 1024,
    low_vram: bool = False,
) -> dict:
    """CAD-to-Sculpture workflow: encodes a base mesh and refines organic details via TRELLIS.2."""
    output_name = sanitize_model_name(output_name)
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
        "5": {"class_type": "Trellis2LoadMesh", "inputs": {"mesh_path": str(Path(mesh_abs_path).resolve())}},
        "6": {
            "class_type": "Trellis2EncodeMesh",
            "inputs": {
                "model_config": ["3", 0],
                "mesh": ["5", 0],
                "resolution": encode_resolution,
            },
        },
        "7": {
            "class_type": "Trellis2RefineMesh",
            "inputs": {
                "model_config": ["3", 0],
                "conditioning": ["4", 0],
                "shape_latent": ["6", 0],
                "seed": int(time.time()) % 2147483647,
                "shape_guidance_strength": 6.5,
                "shape_guidance_rescale": 0.05,
                "shape_sampling_steps": 12,
                "max_tokens": 49152,
            },
        },
        "8": _trellis_mesh_post_node(["7", 0], target_face_count=200000),
        "9": {
            "class_type": "GeomPackSaveMesh",
            "inputs": {"trimesh": ["8", 0], "file_path": f"{output_name}_raw.stl", "format": "stl"},
        },
    }


def _geompack_fill_holes_node(mesh_ref: list) -> dict:
    """Resolves GeometryPack hole-fill node (GeomPackFillHoles_PyMeshFix or GeomPackFillHoles)."""
    cls, schema = _resolve_node_class(("GeomPackFillHoles_PyMeshFix", "GeomPackFillHoles"))
    if cls == "GeomPackFillHoles":
        req_keys = set((schema or {}).get("input", {}).get("required", {}).keys())
        opt_keys = set((schema or {}).get("input", {}).get("optional", {}).keys())
        all_keys = req_keys | opt_keys
        in_key = "trimesh" if "trimesh" in all_keys else "mesh"
        inputs = {in_key: mesh_ref}
        if "method" in all_keys:
            inputs["method"] = "pymeshfix"
        if "max_edges" in all_keys:
            inputs["max_edges"] = 0
        if "refine" in all_keys:
            inputs["refine"] = "true"
        return {"class_type": cls, "inputs": inputs}
    return {
        "class_type": "GeomPackFillHoles_PyMeshFix",
        "inputs": {"mesh": mesh_ref, "max_edges": 0, "refine": "true"},
    }


def build_geometrypack_polish_workflow(
    mesh_rel_path: str,
    output_name: str,
    mode: str = "crisp",
    target_faces: int = 200000,
    sharpen_steps: int = 3,
    normal_threshold: float = 60.0,
    alpha_percent: float = 1.5,
    offset_percent: float = 0.5,
    extract_outer_hull: bool = True,
) -> dict:
    """
    ComfyUI-GeometryPack P1S manifold polish workflow:
    - 'crisp': PyMeshFix fill holes -> CGAL outer-hull self-intersection fix ->
               Two-Step dihedral sharpening -> Quadric Edge Collapse decimation.
    - 'alpha_wrap': CGAL watertight Alpha Wrap -> Quadric Edge Collapse decimation.
    """
    output_name = sanitize_model_name(output_name)
    if mode == "crisp":
        return {
            "1": {"class_type": "GeomPackLoadMesh", "inputs": {"file_path": mesh_rel_path}},
            "2": _geompack_fill_holes_node(["1", 0]),
            "3": {
                "class_type": "GeomPackRemeshSelfIntersections",
                "inputs": {
                    "mesh": ["2", 0],
                    "detect_only": False,
                    "remove_unreferenced": True,
                    "extract_outer_hull": extract_outer_hull,
                    "stitch_all": True,
                },
            },
            "4": {
                "class_type": "GeomPackSharpen_TwoStep",
                "inputs": {
                    "trimesh": ["3", 0],
                    "smooth_steps": sharpen_steps,
                    "normal_threshold": normal_threshold,
                },
            },
            "5": {
                "class_type": "GeomPackDecimate_QuadricEdgeCollapse",
                "inputs": {
                    "trimesh": ["4", 0],
                    "target_face_count": target_faces,
                    "quality_threshold": 0.3,
                    "preserve_boundary": "true",
                    "preserve_normal": "true",
                    "preserve_topology": "true",
                    "planar_quadric": "true",
                },
            },
            "6": {
                "class_type": "GeomPackSaveMesh",
                "inputs": {"trimesh": ["5", 0], "file_path": f"{output_name}_polished.stl", "format": "stl"},
            },
        }

    if mode == "alpha_wrap":
        return {
            "1": {"class_type": "GeomPackLoadMesh", "inputs": {"file_path": mesh_rel_path}},
            "2": {
                "class_type": "GeomPackAlphaWrap",
                "inputs": {
                    "input_mesh": ["1", 0],
                    "alpha_percent": alpha_percent,
                    "offset_percent": offset_percent,
                },
            },
            "3": {
                "class_type": "GeomPackDecimate_QuadricEdgeCollapse",
                "inputs": {
                    "trimesh": ["2", 0],
                    "target_face_count": target_faces,
                    "quality_threshold": 0.3,
                    "preserve_boundary": "true",
                    "preserve_normal": "true",
                    "preserve_topology": "true",
                    "planar_quadric": "true",
                },
            },
            "4": {
                "class_type": "GeomPackSaveMesh",
                "inputs": {"trimesh": ["3", 0], "file_path": f"{output_name}_wrapped.stl", "format": "stl"},
            },
        }

    raise ValueError(f"Unknown GeometryPack polish mode: {mode}. Choose 'crisp' or 'alpha_wrap'.")


def _resolve_hunyuan_v20_model_name() -> str:
    """Resolves the exact model string advertised by Hy3DModelLoader (avoids slash mismatches)."""
    schema = get_node_schema("Hy3DModelLoader")
    if schema:
        model_spec = (schema.get("input", {}).get("required", {}) or {}).get("model")
        if isinstance(model_spec, list) and model_spec and isinstance(model_spec[0], list):
            for cand in model_spec[0]:
                if "hunyuan3d-dit-v2" in str(cand).lower():
                    return str(cand)
    if (SHARED_DIFFUSION_DIR / "hy3dgen" / "hunyuan3d-dit-v2-0-fp16.safetensors").exists():
        return str(Path("hy3dgen") / "hunyuan3d-dit-v2-0-fp16.safetensors")
    return "hunyuan3d-dit-v2-0-fp16.safetensors"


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
    output_name = sanitize_model_name(output_name)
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

    v20_model = _resolve_hunyuan_v20_model_name()
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "2": {
            "class_type": "Hy3DModelLoader",
            "inputs": {
                "model": v20_model,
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
    output_name = sanitize_model_name(output_name)
    v20_model = _resolve_hunyuan_v20_model_name()
    wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": front_img}},
        "2": {
            "class_type": "Hy3DModelLoader",
            "inputs": {
                "model": v20_model,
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


def build_depth_map_workflow(
    image_filename: str,
    output_prefix: str = "depth_map",
    resolution: int = 1024,
    upscale_first: bool = False,
) -> dict:
    """Extracts a Depth-Anything-V2-Large depth map (with optional 4x-UltraSharpV2 pre-upscale)."""
    upscaler_path = SHARED_MODELS_DIR / "upscale_models" / "4x-UltraSharpV2.safetensors"
    use_upscale = bool(upscale_first and upscaler_path.exists())
    wf = {"1": {"class_type": "LoadImage", "inputs": {"image": image_filename}}}
    if use_upscale:
        wf["2"] = {
            "class_type": "UpscaleModelLoader",
            "inputs": {"model_name": "4x-UltraSharpV2.safetensors"},
        }
        wf["3"] = {
            "class_type": "ImageUpscaleWithModel",
            "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]},
        }
        wf["4"] = {
            "class_type": "DepthAnythingV2Preprocessor",
            "inputs": {"image": ["3", 0], "ckpt_name": "depth_anything_v2_vitl.pth", "resolution": resolution},
        }
        wf["5"] = {
            "class_type": "SaveImage",
            "inputs": {"images": ["4", 0], "filename_prefix": output_prefix},
        }
        return wf

    wf["2"] = {
        "class_type": "DepthAnythingV2Preprocessor",
        "inputs": {"image": ["1", 0], "ckpt_name": "depth_anything_v2_vitl.pth", "resolution": resolution},
    }
    wf["3"] = {
        "class_type": "SaveImage",
        "inputs": {"images": ["2", 0], "filename_prefix": output_prefix},
    }
    return wf


def build_chord_heightmap_workflow(
    image_filename: str,
    output_prefix: str = "chord_height",
) -> dict:
    """Converts a surface/texture image into a Poisson-integrated heightmap via ComfyUI-Chord."""
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_filename}},
        "2": {"class_type": "ChordLoadModel", "inputs": {"ckpt_name": "chord_v1.safetensors"}},
        "3": {
            "class_type": "ChordMaterialEstimation",
            "inputs": {"chord_model": ["2", 0], "image": ["1", 0]},
        },
        "4": {"class_type": "ChordNormalToHeight", "inputs": {"normal": ["3", 1]}},
        "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": output_prefix}},
    }


def build_seamless_texture_heightmap_workflow(
    prompt: str,
    output_prefix: str = "seamless_height",
    width: int = 1024,
    height: int = 1024,
    steps: int = 16,
    seed: int = None,
    tiling: str = "enable",
) -> dict:
    """
    Generates a tileable top-down texture using Flux.1-Dev + Universal-Seamless-Tiles,
    then immediately integrates its normal map into a seamless relief heightmap via Chord.
    """
    full_prompt = f"{prompt.strip()}, {SEAMLESS_RELIEF_SUFFIX}"
    use_seed = int(seed if seed is not None else time.time()) % 2147483647
    return {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "flux1-dev-fp8-e4m3fn.safetensors", "weight_dtype": "fp8_e4m3fn"},
        },
        "2": {
            "class_type": "SeamlessTileModelDiT",
            "inputs": {"model": ["1", 0], "tiling": tiling, "seed": use_seed},
        },
        "3": {
            "class_type": "DualCLIPLoader",
            "inputs": {
                "clip_name1": "clip_l.safetensors",
                "clip_name2": "t5xxl_fp8_e4m3fn.safetensors",
                "type": "flux",
            },
        },
        "4": {
            "class_type": "CLIPTextEncodeFlux",
            "inputs": {"clip": ["3", 0], "clip_l": full_prompt, "t5xxl": full_prompt, "guidance": 3.5},
        },
        "5": {
            "class_type": "CLIPTextEncodeFlux",
            "inputs": {"clip": ["3", 0], "clip_l": "", "t5xxl": "", "guidance": 3.5},
        },
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": "flux_ae.safetensors"}},
        "7": {
            "class_type": "MakeCircularVAEDiT",
            "inputs": {"vae": ["6", 0], "tiling": tiling, "copy_vae": "Make a copy"},
        },
        "8": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["2", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["8", 0],
                "seed": use_seed,
                "steps": steps,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "11": {"class_type": "ChordLoadModel", "inputs": {"ckpt_name": "chord_v1.safetensors"}},
        "12": {
            "class_type": "ChordMaterialEstimation",
            "inputs": {"chord_model": ["11", 0], "image": ["10", 0]},
        },
        "13": {"class_type": "ChordNormalToHeight", "inputs": {"normal": ["12", 1]}},
        "14": {"class_type": "SaveImage", "inputs": {"images": ["13", 0], "filename_prefix": output_prefix}},
    }


def _has_flux2_klein_assets() -> bool:
    required = (
        SHARED_DIFFUSION_DIR / "flux-2-klein-base-9b_int8_convrot.safetensors",
        SHARED_MODELS_DIR / "loras" / "flux-2-klein-9b_distill_lora_avg_rank_345_bf16.safetensors",
        SHARED_MODELS_DIR / "text_encoders" / "qwen_3_8b_fp8mixed.safetensors",
        SHARED_MODELS_DIR / "vae" / "flux2-vae.safetensors",
    )
    return all(p.exists() for p in required)


def _select_qwen_image_assets() -> tuple[str, str]:
    unet_nvfp4 = SHARED_DIFFUSION_DIR / "qwen-image-2.1-step90000-NVFP4-comfy.safetensors"
    unet_int8 = SHARED_DIFFUSION_DIR / "qwen-image-2.1-step90000-INT8-ConvRot-comfy.safetensors"
    unet_name = unet_nvfp4.name if unet_nvfp4.exists() else unet_int8.name

    vae_fix = SHARED_MODELS_DIR / "vae" / "texture_fix_vae_for_qwen_image_2.1_bf16.safetensors"
    vae_base = SHARED_MODELS_DIR / "vae" / "qwen_image_vae.safetensors"
    vae_name = vae_fix.name if vae_fix.exists() else vae_base.name
    return unet_name, vae_name


def build_print_concept_workflow(
    prompt: str,
    output_prefix: str = "print_concept",
    width: int = 1024,
    height: int = 1024,
    steps: int = None,
    seed: int = None,
    backend: str = "auto",
    append_print_suffix: bool = True,
) -> dict:
    """
    Builds a 2D concept-art workflow tuned for watertight FDM 3D conversion or signage/HueForge:
    - 'auto': picks 'flux2_klein' (4-step fast) if assets exist, else 'flux1_dev'.
    - 'flux2_klein': FLUX.2 Klein 9B INT8 + Distill LoRA + Qwen-3-8B text encoder.
    - 'qwen_text': Qwen-Image 2.1 (best for Cyrillic/typography/signage/HueForge posters).
    - 'flux1_dev': Flux.1-Dev FP8 fallback.
    """
    chosen = backend
    if chosen == "auto":
        chosen = "flux2_klein" if _has_flux2_klein_assets() else "flux1_dev"

    full_prompt = f"{prompt.strip()}, {PRINT_CONCEPT_SUFFIX}" if append_print_suffix else prompt.strip()
    use_seed = int(seed if seed is not None else time.time()) % 2147483647

    if chosen == "flux2_klein":
        use_steps = 4 if steps is None else steps
        return {
            "1": {
                "class_type": "UNETLoader",
                "inputs": {"unet_name": "flux-2-klein-base-9b_int8_convrot.safetensors", "weight_dtype": "default"},
            },
            "2": {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {
                    "model": ["1", 0],
                    "lora_name": "flux-2-klein-9b_distill_lora_avg_rank_345_bf16.safetensors",
                    "strength_model": 1.0,
                },
            },
            "3": {
                "class_type": "CLIPLoader",
                "inputs": {"clip_name": "qwen_3_8b_fp8mixed.safetensors", "type": "flux2"},
            },
            "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": full_prompt}},
            "5": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["4", 0], "guidance": 3.5}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": ""}},
            "7": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
            "8": {
                "class_type": "EmptyFlux2LatentImage",
                "inputs": {"width": width, "height": height, "batch_size": 1},
            },
            "9": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["2", 0],
                    "positive": ["5", 0],
                    "negative": ["6", 0],
                    "latent_image": ["8", 0],
                    "seed": use_seed,
                    "steps": use_steps,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "simple",
                    "denoise": 1.0,
                },
            },
            "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
            "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": output_prefix}},
        }

    if chosen == "qwen_text":
        use_steps = 20 if steps is None else steps
        unet_name, vae_name = _select_qwen_image_assets()
        qwen_inputs = {
            "clip": ["2", 0],
            "prompt": full_prompt,
            "negative_prompt": "blurry, low contrast, thin fragile floating pieces, watermark",
            "vae": ["3", 0],
        }
        schema = get_node_schema("TextEncodeQwenImage21")
        all_keys = set((schema or {}).get("input", {}).get("required", {}).keys()) | set(
            (schema or {}).get("input", {}).get("optional", {}).keys()
        )
        if "width" in all_keys and "height" in all_keys:
            qwen_inputs["width"] = int(width)
            qwen_inputs["height"] = int(height)
        else:
            qwen_inputs["resolution"] = int(max(width, height))
            if width != height:
                print(
                    f"[!] TextEncodeQwenImage21 uses scalar 'resolution'; using {max(width, height)} "
                    f"(requested {width}x{height})."
                )
        return {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
            "2": {
                "class_type": "CLIPLoader",
                "inputs": {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image"},
            },
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
            "4": {"class_type": "TextEncodeQwenImage21", "inputs": qwen_inputs},
            "5": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["1", 0],
                    "positive": ["4", 0],
                    "negative": ["4", 1],
                    "latent_image": ["4", 2],
                    "seed": use_seed,
                    "steps": use_steps,
                    "cfg": 4.0,
                    "sampler_name": "euler",
                    "scheduler": "simple",
                    "denoise": 1.0,
                },
            },
            "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["3", 0]}},
            "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": output_prefix}},
        }

    if chosen == "flux1_dev":
        use_steps = 20 if steps is None else steps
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
                    "steps": use_steps,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "simple",
                    "denoise": 1.0,
                },
            },
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["5", 0]}},
            "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": output_prefix}},
        }

    raise ValueError(f"Unknown concept backend: {backend}. Choose 'auto', 'flux2_klein', 'qwen_text', or 'flux1_dev'.")


def generate_print_concept_image(
    prompt: str,
    output_png: str = None,
    steps: int = None,
    backend: str = "auto",
    append_print_suffix: bool = True,
    width: int = 1024,
    height: int = 1024,
) -> str:
    """Generates an FDM-friendly 2D concept image for the 2D Visual Gate."""
    ensure_comfyui_running()
    prefix = f"concept_{int(time.time())}"
    wf = build_print_concept_workflow(
        prompt,
        output_prefix=prefix,
        width=width,
        height=height,
        steps=steps,
        backend=backend,
        append_print_suffix=append_print_suffix,
    )
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)
    return _extract_saved_image(item, output_png=output_png)


def extract_depth_map(
    image_path: str,
    output_png: str = None,
    resolution: int = 1024,
    upscale_first: bool = False,
) -> str:
    """Extracts a Depth-Anything-V2-Large depth map for bas-relief generation."""
    ensure_comfyui_running()
    image_name = _stage_input_image(image_path)
    prefix = f"depth_{int(time.time())}"
    wf = build_depth_map_workflow(image_name, output_prefix=prefix, resolution=resolution, upscale_first=upscale_first)
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)
    return _extract_saved_image(item, output_png=output_png)


def extract_texture_heightmap(image_path: str, output_png: str = None) -> str:
    """Extracts a Poisson-integrated relief heightmap from any surface texture via ComfyUI-Chord."""
    ensure_comfyui_running()
    image_name = _stage_input_image(image_path)
    prefix = f"chord_h_{int(time.time())}"
    wf = build_chord_heightmap_workflow(image_name, output_prefix=prefix)
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)
    return _extract_saved_image(item, output_png=output_png)


def generate_seamless_relief_heightmap(
    prompt: str,
    output_png: str = None,
    width: int = 1024,
    height: int = 1024,
    steps: int = 16,
    tiling: str = "enable",
    seed: int = None,
) -> str:
    """Generates a tileable 3D-printable relief heightmap using Universal-Seamless-Tiles + Chord."""
    ensure_comfyui_running()
    prefix = f"seamless_h_{int(time.time())}"
    wf = build_seamless_texture_heightmap_workflow(
        prompt,
        output_prefix=prefix,
        width=width,
        height=height,
        steps=steps,
        seed=seed,
        tiling=tiling,
    )
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)
    return _extract_saved_image(item, output_png=output_png)


def _locate_generated_mesh(history_item: dict, model_name: str, started_after: float = 0.0) -> Path:
    """
    Locates the exported mesh strictly from ComfyUI history outputs or model_name-scoped
    files inside COMFY_OUTPUT_DIRS (never falls back to unrelated newest STL files).
    """
    for out_node in history_item.get("outputs", {}).values():
        for key in ("text", "file_path", "glb_path", "mesh", "meshes"):
            vals = out_node.get(key)
            if isinstance(vals, list):
                for v in vals:
                    if isinstance(v, dict):
                        fname = v.get("filename") or v.get("file_path") or ""
                        sub = v.get("subfolder", "")
                        if not fname:
                            continue
                        p = Path(sub) / fname if sub else Path(fname)
                    else:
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
        for ext in (".stl", ".obj", ".glb"):
            for suffix in ("_raw", "_polished", "_wrapped"):
                c = od / f"{model_name}{suffix}{ext}"
                if c.exists() and (started_after <= 0.0 or c.stat().st_mtime >= started_after - 2.0):
                    return c
                matches = [
                    m for m in od.glob(f"{model_name}{suffix}*{ext}")
                    if started_after <= 0.0 or m.stat().st_mtime >= started_after - 2.0
                ]
                matches.sort(key=lambda x: x.stat().st_mtime, reverse=True)
                if matches:
                    return matches[0]

    raise FileNotFoundError(
        f"Could not locate generated 3D mesh for '{model_name}' in ComfyUI outputs "
        f"({[str(d) for d in COMFY_OUTPUT_DIRS]})."
    )


def polish_mesh_geometrypack(
    input_mesh: str,
    output_stl: str,
    mode: str = "crisp",
    target_faces: int = 200000,
    bed_cut_mm: float = 0.40,
    sharpen_steps: int = 3,
    normal_threshold: float = 60.0,
    alpha_percent: float = 1.5,
    offset_percent: float = 0.5,
    extract_outer_hull: bool = True,
    run_audit: bool = True,
) -> dict:
    """Polishes a mesh via ComfyUI-GeometryPack and grounds/cuts the bottom cleanly."""
    ensure_comfyui_running()
    rel_mesh = _stage_input_mesh(input_mesh)
    stem = sanitize_model_name(Path(output_stl).stem)
    wf = build_geometrypack_polish_workflow(
        mesh_rel_path=rel_mesh,
        output_name=stem,
        mode=mode,
        target_faces=target_faces,
        sharpen_steps=sharpen_steps,
        normal_threshold=normal_threshold,
        alpha_percent=alpha_percent,
        offset_percent=offset_percent,
        extract_outer_hull=extract_outer_hull,
    )
    t_submit = time.time()
    prompt_id, _ = submit_workflow(wf)
    item = wait_for_prompt(prompt_id)
    raw_polished = _locate_generated_mesh(item, stem, started_after=t_submit)

    Path(output_stl).parent.mkdir(parents=True, exist_ok=True)
    from blender_mesh_tools import planar_bed_cut
    planar_bed_cut(str(raw_polished), str(output_stl), bed_cut_mm=bed_cut_mm, ground_z0=True)

    if run_audit:
        report, _ = run_dfm_audit(str(output_stl))
        return report
    return {"output_stl": str(Path(output_stl).resolve())}


def _postprocess_raw_mesh(
    scaled_stl: str,
    out_stl: str,
    postprocess: str = "crisp",
    voxel_remesh_mm: float = 0.30,
    bed_cut_mm: float = 0.40,
) -> dict:
    """Applies GeometryPack crisp/alpha_wrap polish with automatic Blender voxel fallback if non-manifold."""
    from blender_mesh_tools import repair_and_remesh

    if postprocess in ("crisp", "alpha_wrap"):
        try:
            report = polish_mesh_geometrypack(
                scaled_stl,
                out_stl,
                mode=postprocess,
                bed_cut_mm=bed_cut_mm,
                run_audit=True,
            )
            topo = report.get("topology") or {}
            shell_count = topo.get("shell_count", report.get("bodies", 0))
            if report.get("is_watertight") and shell_count == 1:
                return report
            print(
                f"[!] GeometryPack '{postprocess}' was not single-body watertight "
                f"(watertight={report.get('is_watertight')}, shells={shell_count}); "
                "falling back to Blender Voxel Remesh..."
            )
        except Exception as exc:
            print(f"[!] GeometryPack '{postprocess}' failed ({exc}); falling back to Blender Voxel Remesh...")

    repair_and_remesh(scaled_stl, out_stl, voxel_size=voxel_remesh_mm, bed_cut_mm=bed_cut_mm, max_faces=250000)
    report, _ = run_dfm_audit(out_stl)
    return report


def _normalize_and_scale_mesh(raw_file: Path, scaled_tmp: str, target_height_mm: float, y_up_to_z_up: bool = False):
    import numpy as np
    import trimesh

    mesh = trimesh.load(str(raw_file), force="mesh")
    if y_up_to_z_up:
        rot = trimesh.transformations.rotation_matrix(np.radians(90.0), [1.0, 0.0, 0.0])
        mesh.apply_transform(rot)
    current_h = float(mesh.extents[2])
    if current_h > 1e-6 and target_height_mm > 0 and abs(current_h - target_height_mm) > 0.5:
        mesh.apply_scale(float(target_height_mm) / current_h)
    mesh.export(scaled_tmp)


def refine_cad_mesh(
    blockout_mesh_path: str,
    concept_image_path: str,
    model_name: str,
    resolution: str = "1024_cascade",
    target_dir: str = None,
    target_height_mm: float = None,
    postprocess: str = "crisp",
    bed_cut_mm: float = 0.40,
    y_up_to_z_up: bool = False,
) -> dict:
    """Refines a CAD/Blender blockout mesh with organic details guided by a concept image."""
    model_name = sanitize_model_name(model_name)
    ensure_comfyui_running()

    blockout_abs = Path(blockout_mesh_path).resolve()
    if not blockout_abs.exists():
        raise FileNotFoundError(f"Blockout mesh not found: {blockout_abs}")

    import trimesh
    if target_height_mm is None:
        blockout_m = trimesh.load(str(blockout_abs), force="mesh")
        target_height_mm = float(blockout_m.extents[2]) if blockout_m.extents[2] > 0 else 80.0

    if target_dir is None:
        target_dir = str(ROOT_DIR / "projects" / model_name / "models")

    image_name = _stage_input_image(concept_image_path)
    wf = build_trellis_refine_workflow(str(blockout_abs), image_name, model_name, resolution=resolution)
    t_submit = time.time()
    prompt_id, _ = submit_workflow(wf)
    history_item = wait_for_prompt(prompt_id)
    raw_file = _locate_generated_mesh(history_item, model_name, started_after=t_submit)

    os.makedirs(target_dir, exist_ok=True)
    scaled_tmp = os.path.join(target_dir, f"{model_name}_scaled_tmp.stl")
    out_stl = os.path.join(target_dir, f"{model_name}.stl")
    out_3mf = os.path.join(target_dir, f"{model_name}.3mf")

    try:
        _normalize_and_scale_mesh(raw_file, scaled_tmp, target_height_mm, y_up_to_z_up=y_up_to_z_up)
        report = _postprocess_raw_mesh(scaled_tmp, out_stl, postprocess=postprocess, bed_cut_mm=bed_cut_mm)
    finally:
        Path(scaled_tmp).unlink(missing_ok=True)

    clean_m = trimesh.load(out_stl, force="mesh")
    clean_m.export(out_3mf)
    return report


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
    postprocess: str = "crisp",
    y_up_to_z_up: bool = False,
) -> dict:
    model_name = sanitize_model_name(model_name)
    ensure_comfyui_running()

    if target_dir is None:
        target_dir = str(ROOT_DIR / "projects" / model_name / "models")

    image_name = _stage_input_image(image_path)
    print(f"[*] Dispatching 3D generation ({engine.upper()}, res={resolution}, post={postprocess}) for '{image_name}'...")

    if engine == "trellis":
        workflow = build_trellis_workflow(image_name, model_name, resolution=resolution, low_vram=False)
    elif engine == "trellis_mv":
        ev = extra_views or {}
        workflow = build_trellis_multiview_workflow(
            front_img=image_name,
            back_img=_stage_input_image(ev["back"]) if ev.get("back") else None,
            left_img=_stage_input_image(ev["left"]) if ev.get("left") else None,
            right_img=_stage_input_image(ev["right"]) if ev.get("right") else None,
            top_img=_stage_input_image(ev["top"]) if ev.get("top") else None,
            bottom_img=_stage_input_image(ev["bottom"]) if ev.get("bottom") else None,
            output_name=model_name,
            resolution=resolution,
            low_vram=False,
        )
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
        raise ValueError(f"Unknown engine: {engine}. Choose 'trellis', 'trellis_mv', 'hunyuan', or 'hunyuan_mv'.")

    t_submit = time.time()
    prompt_id, _ = submit_workflow(workflow)
    history_item = wait_for_prompt(prompt_id)
    raw_file = _locate_generated_mesh(history_item, model_name, started_after=t_submit)

    os.makedirs(target_dir, exist_ok=True)
    scaled_tmp = os.path.join(target_dir, f"{model_name}_scaled_tmp.stl")
    out_stl = os.path.join(target_dir, f"{model_name}.stl")
    out_3mf = os.path.join(target_dir, f"{model_name}.3mf")

    import trimesh
    try:
        _normalize_and_scale_mesh(raw_file, scaled_tmp, target_height_mm, y_up_to_z_up=y_up_to_z_up)
        report = _postprocess_raw_mesh(
            scaled_tmp,
            out_stl,
            postprocess=postprocess,
            voxel_remesh_mm=voxel_remesh_mm,
            bed_cut_mm=bed_cut_mm,
        )
    finally:
        Path(scaled_tmp).unlink(missing_ok=True)

    clean_m = trimesh.load(out_stl, force="mesh")
    clean_m.export(out_3mf)
    return report


def _print_status():
    alive = is_comfyui_alive()
    has_trellis = (SHARED_MODELS_DIR / "trellis2" / "ckpts" / "slat_flow_img2shape_dit_1_3B_1024_bf16.safetensors").exists()
    has_v21 = (SHARED_DIFFUSION_DIR / "hunyuan_3d_v2.1.safetensors").exists()
    has_geompack = (CUI_NODES_DIR / "ComfyUI-GeometryPack").exists()
    has_chord = (SHARED_MODELS_DIR / "checkpoints" / "chord_v1.safetensors").exists()
    has_depth = (CUI_NODES_DIR / "comfyui_controlnet_aux" / "ckpts" / "depth-anything" / "Depth-Anything-V2-Large" / "depth_anything_v2_vitl.pth").exists()
    has_seamless = (CUI_NODES_DIR / "ComfyUI-Universal-Seamless-Tiles").exists()
    has_klein = _has_flux2_klein_assets()
    has_qwen = (
        (SHARED_DIFFUSION_DIR / "qwen-image-2.1-step90000-NVFP4-comfy.safetensors").exists()
        or (SHARED_DIFFUSION_DIR / "qwen-image-2.1-step90000-INT8-ConvRot-comfy.safetensors").exists()
    )
    has_upscale = (SHARED_MODELS_DIR / "upscale_models" / "4x-UltraSharpV2.safetensors").exists()

    print("\n=== COMFYUI MULTI-ENGINE STATUS (P1S) ===")
    print(f"URL:               {COMFYUI_URL}")
    print(f"Server:            {'ONLINE' if alive else 'OFFLINE (run scripts/start_comfyui.bat or --start)'}")
    print(f"Trellis 2 (1024):  {'READY' if has_trellis else 'MISSING'}")
    print(f"Hunyuan 2.1:       {'READY' if has_v21 else 'MISSING (fallback v2.0)'}")
    print(f"GeometryPack:      {'READY' if has_geompack else 'MISSING'}")
    print(f"Chord Heightmap:   {'READY' if has_chord else 'MISSING'}")
    print(f"Depth-Anything-V2: {'READY' if has_depth else 'MISSING'}")
    print(f"Seamless-Tiles:    {'READY' if has_seamless else 'MISSING'}")
    print(f"FLUX.2 Klein 9B:   {'READY' if has_klein else 'MISSING (fallback Flux.1)'}")
    print(f"Qwen-Image 2.1:    {'READY' if has_qwen else 'MISSING'}")
    print(f"4x-UltraSharpV2:   {'READY' if has_upscale else 'MISSING'}")
    print("=========================================\n")


def main():
    parser = argparse.ArgumentParser(description="ComfyUI 3D Multi-Engine Client (Bambu Lab P1S)")
    parser.add_argument("--image", help="Optional concept image (front view) to convert to 3D or refine", default=None)
    parser.add_argument("--back", help="Optional back view image for trellis_mv / hunyuan_mv", default=None)
    parser.add_argument("--left", help="Optional left view image for trellis_mv / hunyuan_mv", default=None)
    parser.add_argument("--right", help="Optional right view image for trellis_mv / hunyuan_mv", default=None)
    parser.add_argument("--top", help="Optional top view image for trellis_mv", default=None)
    parser.add_argument("--bottom", help="Optional bottom view image for trellis_mv", default=None)
    parser.add_argument("--name", help="Model/project name", default="ai_model")
    parser.add_argument("--engine", choices=["trellis", "trellis_mv", "hunyuan", "hunyuan_mv"], default="trellis")
    parser.add_argument("--resolution", choices=["512", "1024", "1024_cascade", "1536_cascade"], default="1024_cascade")
    parser.add_argument("--height", type=float, default=None, help="Target Z height in mm (default 80 for generate_3d; blockout Z for --refine-mesh)")
    parser.add_argument("--y-up-to-z-up", action="store_true", help="Rotate raw mesh +90 deg around X before scaling")
    parser.add_argument("--postprocess", choices=["crisp", "alpha_wrap", "voxel"], default="crisp", help="Mesh healing mode")
    parser.add_argument("--polish", help="Standalone GeometryPack polish + bed-cut on an existing mesh", default=None)
    parser.add_argument("--refine-mesh", help="CAD/Blender blockout mesh for Trellis 2 refinement (requires --image)", default=None)
    parser.add_argument("--depth-from", help="Extract Depth-Anything-V2-Large depth map from image", default=None)
    parser.add_argument("--height-from", help="Extract Chord Poisson heightmap from texture image", default=None)
    parser.add_argument("--seamless-relief", help="Prompt to generate a seamless tileable relief heightmap", default=None)
    parser.add_argument("--to-stl", help="Optional STL output path to convert depth/heightmap via relief_generator", default=None)
    parser.add_argument("--width-mm", type=float, default=100.0, help="Relief width in mm when --to-stl is used")
    parser.add_argument("--upscale", action="store_true", help="Pre-upscale with 4x-UltraSharpV2 before --depth-from")
    parser.add_argument("--concept", help="Generate a 2D Visual Gate concept image from prompt", default=None)
    parser.add_argument("--concept-backend", choices=["auto", "flux2_klein", "qwen_text", "flux1_dev"], default="auto")
    parser.add_argument("--free-vram", action="store_true", help="Free ComfyUI VRAM before/between runs")
    parser.add_argument("--start", action="store_true", help="Ensure ComfyUI server is running (auto-starts if offline)")
    args = parser.parse_args()

    if args.start:
        start_info = ensure_comfyui_running()
        if not any([args.free_vram, args.polish, args.refine_mesh, args.image, args.depth_from, args.height_from, args.seamless_relief, args.concept]):
            print(json.dumps(start_info, indent=2, ensure_ascii=False))
            return

    if args.free_vram:
        ok = free_comfyui_vram()
        print(json.dumps({"free_vram": ok}, indent=2))
        if not any([args.polish, args.refine_mesh, args.image, args.depth_from, args.height_from, args.seamless_relief, args.concept]):
            return

    if args.polish:
        out_stl = args.to_stl or str(Path(args.polish).with_name(f"{Path(args.polish).stem}_polished.stl"))
        mode = args.postprocess if args.postprocess in ("crisp", "alpha_wrap") else "crisp"
        rep = polish_mesh_geometrypack(args.polish, out_stl, mode=mode)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return

    if args.refine_mesh:
        if not args.image:
            parser.error("--refine-mesh requires --image (concept reference)")
        rep = refine_cad_mesh(
            args.refine_mesh,
            args.image,
            args.name,
            resolution=args.resolution,
            target_height_mm=args.height,
            postprocess=args.postprocess,
            y_up_to_z_up=args.y_up_to_z_up,
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return

    if args.concept:
        png = generate_print_concept_image(args.concept, backend=args.concept_backend)
        print(json.dumps({"concept_png": png, "backend": args.concept_backend}, indent=2, ensure_ascii=False))
        return

    if args.depth_from or args.height_from or args.seamless_relief:
        if args.depth_from:
            hmap_png = extract_depth_map(args.depth_from, upscale_first=args.upscale)
        elif args.height_from:
            hmap_png = extract_texture_heightmap(args.height_from)
        else:
            hmap_png = generate_seamless_relief_heightmap(args.seamless_relief)

        result = {"heightmap_png": hmap_png}
        if args.to_stl:
            from relief_generator import heightmap_to_printable_relief
            rep = heightmap_to_printable_relief(hmap_png, output_stl=args.to_stl, width_mm=args.width_mm)
            result["dfm_report"] = rep
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if args.image:
        extra_views = {
            k: v for k, v in (
                ("back", args.back),
                ("left", args.left),
                ("right", args.right),
                ("top", args.top),
                ("bottom", args.bottom),
            ) if v
        }
        rep = generate_3d(
            args.image,
            args.name,
            engine=args.engine,
            resolution=args.resolution,
            target_height_mm=80.0 if args.height is None else args.height,
            extra_views=extra_views or None,
            postprocess=args.postprocess,
            y_up_to_z_up=args.y_up_to_z_up,
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return

    _print_status()


if __name__ == "__main__":
    main()
