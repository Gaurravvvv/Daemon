import logging
import os
import posixpath
import zipfile
import tempfile
import shutil
import numpy as np
from PIL import Image
import time
from storage import should_use_presigned_download, should_use_presigned_upload, storage

logger = logging.getLogger(__name__)

# ── Auto-detect GPU availability (PyTorch CUDA in daemon-worker-train, or CuPy) ──
USE_GPU = False
GPU_BACKEND = None
GPU_DEVICE_ID = 0
if os.environ.get("FORCE_CPU", "").lower() not in ("1", "true", "yes"):
    try:
        import torch

        if torch.cuda.is_available() and torch.cuda.device_count() > 0:
            GPU_DEVICE_ID = int(os.environ.get("GPU_DEVICE_ID", "0"))
            if GPU_DEVICE_ID >= torch.cuda.device_count() or GPU_DEVICE_ID < 0:
                GPU_DEVICE_ID = 0
            _test = torch.zeros(2, dtype=torch.float32, device=f"cuda:{GPU_DEVICE_ID}")
            _test += 1.0
            torch.cuda.synchronize(GPU_DEVICE_ID)
            del _test
            torch.cuda.empty_cache()

            USE_GPU = True
            GPU_BACKEND = "torch"
            dev_name = torch.cuda.get_device_name(GPU_DEVICE_ID)
            logger.info(f"[ImageStrategy] GPU ENABLED via PyTorch CUDA: {dev_name} (Device {GPU_DEVICE_ID})")
    except ImportError:
        pass
    except Exception as e:
        logger.warning(f"[ImageStrategy] PyTorch CUDA probe failed ({e}).")

if not USE_GPU and os.environ.get("FORCE_CPU", "").lower() not in ("1", "true", "yes"):
    try:
        import cupy as cp  # type: ignore

        if cp.cuda.runtime.getDeviceCount() > 0:
            GPU_DEVICE_ID = int(os.environ.get("GPU_DEVICE_ID", "0"))
            if GPU_DEVICE_ID >= cp.cuda.runtime.getDeviceCount() or GPU_DEVICE_ID < 0:
                GPU_DEVICE_ID = 0
            cp.cuda.Device(GPU_DEVICE_ID).use()

            _test = cp.zeros(2, dtype=cp.float32)
            _test += 1.0
            cp.cuda.Stream.null.synchronize()
            del _test
            cp.get_default_memory_pool().free_all_blocks()

            USE_GPU = True
            GPU_BACKEND = "cupy"
            dev_props = cp.cuda.runtime.getDeviceProperties(GPU_DEVICE_ID)
            dev_name = dev_props.get("name", b"Unknown GPU")
            if isinstance(dev_name, bytes):
                dev_name = dev_name.decode("utf-8", errors="replace")
            logger.info(f"[ImageStrategy] GPU ENABLED via CuPy: {dev_name} (Device {GPU_DEVICE_ID})")
        else:
            logger.info("[ImageStrategy] No CUDA GPU detected. CPU fallback ready.")
    except ImportError:
        logger.info("[ImageStrategy] No CUDA backend available in this container. CPU fallback ready.")
    except Exception as e:
        logger.warning(f"[ImageStrategy] GPU initialization/compute test failed ({e}). CPU fallback ready.")
else:
    if os.environ.get("FORCE_CPU", "").lower() in ("1", "true", "yes"):
        logger.info("[ImageStrategy] FORCE_CPU set. Running on CPU.")


def _sobel_edge_detect(img_array, use_gpu: bool = True):
    """Apply Sobel edge detection using GPU tensors (PyTorch CUDA / CuPy) or CPU (NumPy)."""
    if use_gpu and GPU_BACKEND == "torch":
        import torch

        device = torch.device(f"cuda:{GPU_DEVICE_ID}")
        img_f = torch.as_tensor(img_array, dtype=torch.float32, device=device)
        if img_f.ndim == 3:
            gray = 0.2989 * img_f[:, :, 0] + 0.5870 * img_f[:, :, 1] + 0.1140 * img_f[:, :, 2]
        else:
            gray = img_f
        h, w = gray.shape
        padded = torch.nn.functional.pad(gray.unsqueeze(0).unsqueeze(0), (1, 1, 1, 1), mode="replicate").squeeze(0).squeeze(0)
        sobel_x = ((-1.0, 0.0, 1.0), (-2.0, 0.0, 2.0), (-1.0, 0.0, 1.0))
        sobel_y = ((-1.0, -2.0, -1.0), (0.0, 0.0, 0.0), (1.0, 2.0, 1.0))
        gx = torch.zeros_like(gray)
        gy = torch.zeros_like(gray)
        for i in range(3):
            for j in range(3):
                kx = sobel_x[i][j]
                if kx != 0.0:
                    gx += kx * padded[i:i + h, j:j + w]
                ky = sobel_y[i][j]
                if ky != 0.0:
                    gy += ky * padded[i:i + h, j:j + w]
        edges = torch.sqrt(gx ** 2 + gy ** 2)
        edges = (edges / (edges.max() + 1e-5)) * 255.0
        result = edges.to(torch.uint8).cpu().numpy()
        del img_f, gray, padded, gx, gy, edges
        return result

    if use_gpu and GPU_BACKEND == "cupy":
        import cupy as xp  # type: ignore
    else:
        import numpy as xp

    img_f = xp.asarray(img_array, dtype=xp.float32)

    if img_f.ndim == 3:
        gray = 0.2989 * img_f[:, :, 0] + 0.5870 * img_f[:, :, 1] + 0.1140 * img_f[:, :, 2]
    else:
        gray = img_f

    sobel_x = xp.array([[-1, 0, 1],
                         [-2, 0, 2],
                         [-1, 0, 1]], dtype=xp.float32)
    sobel_y = xp.array([[-1, -2, -1],
                         [ 0,  0,  0],
                         [ 1,  2,  1]], dtype=xp.float32)

    h, w = gray.shape
    padded = xp.pad(gray, 1, mode='edge')

    gx = xp.zeros_like(gray)
    gy = xp.zeros_like(gray)
    for i in range(3):
        for j in range(3):
            kx = sobel_x[i, j]
            if kx != 0:
                gx += kx * padded[i:i+h, j:j+w]
            ky = sobel_y[i, j]
            if ky != 0:
                gy += ky * padded[i:i+h, j:j+w]

    edges = xp.sqrt(gx**2 + gy**2)
    edges = (edges / (edges.max() + 1e-5)) * 255.0
    if use_gpu and GPU_BACKEND == "cupy":
        import cupy as cp  # type: ignore
        return cp.asnumpy(edges.astype(cp.uint8))
    return edges.astype(xp.uint8)


def _contrast_enhance(img_array, factor=1.5, use_gpu: bool = True):
    """Contrast enhancement via histogram stretching."""
    if use_gpu and GPU_BACKEND == "torch":
        import torch

        device = torch.device(f"cuda:{GPU_DEVICE_ID}")
        img_f = torch.as_tensor(img_array, dtype=torch.float32, device=device)
        mean_val = torch.mean(img_f)
        enhanced = (img_f - mean_val) * factor + mean_val
        enhanced = torch.clamp(enhanced, 0.0, 255.0)
        result = enhanced.to(torch.uint8).cpu().numpy()
        del img_f, enhanced
        return result

    if use_gpu and GPU_BACKEND == "cupy":
        import cupy as xp  # type: ignore
    else:
        import numpy as xp

    img_f = xp.asarray(img_array, dtype=xp.float32)
    mean_val = xp.mean(img_f)
    enhanced = (img_f - mean_val) * factor + mean_val
    enhanced = xp.clip(enhanced, 0, 255)
    if use_gpu and GPU_BACKEND == "cupy":
        import cupy as cp  # type: ignore
        return cp.asnumpy(enhanced.astype(cp.uint8))
    return enhanced.astype(xp.uint8)


def _is_safe_zip_member(member_name: str) -> bool:
    """Return True iff an archive entry path is relative and free of traversal."""
    if not member_name or not isinstance(member_name, str):
        return False
    if "\x00" in member_name:
        return False
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/"):
        return False
    raw_parts = normalized.split("/")
    if ":" in raw_parts[0]:
        return False
    if any(part == ".." for part in raw_parts):
        return False
    norm_path = posixpath.normpath(normalized)
    if norm_path.startswith("/") or norm_path == ".." or norm_path.startswith("../"):
        return False
    if ".." in norm_path.split("/"):
        return False
    return True


class ImageProcessingStrategy:
    @staticmethod
    def execute(task_payload: dict) -> dict:
        global USE_GPU
        task_id = task_payload.get("task_id")
        job_id = task_payload.get("job_id")
        raw_data_url = task_payload.get("raw_data_url") or ""
        raw_data_get_url = task_payload.get("raw_data_get_url")
        put_urls = task_payload.get("result_put_urls") or {}
        chunk_index = task_payload.get("chunk_index", 0)
        compute_mode = task_payload.get("compute_mode", "any")

        # Honor explicit cpu_only requests
        if compute_mode == "cpu_only":
            run_on_gpu = False
            device_name = "CPU (forced by task)"
        else:
            run_on_gpu = USE_GPU
            device_name = "GPU" if run_on_gpu else "CPU"
        
        logger.info(f"[ImageStrategy] Executing task {task_id} on {device_name} (compute_mode: {compute_mode})")
        
        use_presigned_in = should_use_presigned_download(storage, raw_data_get_url)
        bucket = os.environ.get("MINIO_BUCKET", "daemon-jobs")
        object_name = ""
        if raw_data_url and str(raw_data_url).startswith("minio://"):
            parts = str(raw_data_url)[len("minio://"):].split("/", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(f"Malformed MinIO URL: {raw_data_url}")
            bucket = parts[0]
            object_name = parts[1]
        elif not use_presigned_in:
            raise ValueError(f"Invalid raw_data_url format: {raw_data_url}")
        
        # 2. Download the ZIP file using cross-platform temp directory
        temp_dir = os.path.join(tempfile.gettempdir(), "daemon_worker")
        os.makedirs(temp_dir, exist_ok=True)
        local_zip_path = os.path.join(temp_dir, f"{task_id}_payload.zip")
        extract_dir = os.path.join(temp_dir, f"{task_id}_extract")
        os.makedirs(extract_dir, exist_ok=True)
        
        try:
            if use_presigned_in:
                downloaded = storage.download_from_url(raw_data_get_url, local_zip_path)
            else:
                downloaded = storage.download_data(bucket, object_name, local_zip_path)
            if not downloaded:
                raise Exception("Failed to download payload from MinIO")

            valid_extensions = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
            with zipfile.ZipFile(local_zip_path, 'r') as zf:
                for member in zf.namelist():
                    if not _is_safe_zip_member(member):
                        raise ValueError(f"Unsafe ZIP path detected: {member}")

                all_files = [
                    f for f in zf.namelist() 
                    if not f.endswith('/') 
                    and f.lower().endswith(valid_extensions)
                    and not os.path.basename(f).startswith('.')
                ]
                
                if not all_files:
                    raise Exception("No valid image files (.jpg, .png, etc.) found in the uploaded ZIP payload.")
                    
                target_image_name = all_files[chunk_index % len(all_files)]
                zf.extract(target_image_name, extract_dir)
                
            img_path = os.path.join(extract_dir, target_image_name)
            
            # 4. Load image into array (context-managed so file handles close before rmtree on Windows)
            logger.info(f"Processing image {target_image_name} on [{device_name}]...")
            with Image.open(img_path) as raw_img:
                img = raw_img.convert('RGB') if raw_img.mode != 'RGB' else raw_img
                img_array = np.array(img)
            
            start_time = time.time()
            
            # 5. GPU/CPU Processing Pipeline
            actual_device = device_name
            if run_on_gpu:
                try:
                    edges_cpu = _sobel_edge_detect(img_array, use_gpu=True)
                    enhanced_cpu = _contrast_enhance(img_array, use_gpu=True)
                    if GPU_BACKEND == "torch":
                        import torch
                        torch.cuda.empty_cache()
                    elif GPU_BACKEND == "cupy":
                        import cupy as cp  # type: ignore
                        cp.get_default_memory_pool().free_all_blocks()
                except Exception as gpu_err:
                    logger.warning(f"[ImageStrategy] GPU processing failed ({gpu_err}), falling back to CPU")
                    if GPU_BACKEND == "torch":
                        try:
                            import torch
                            torch.cuda.empty_cache()
                        except Exception:
                            pass
                    elif GPU_BACKEND == "cupy":
                        try:
                            import cupy as cp  # type: ignore
                            cp.get_default_memory_pool().free_all_blocks()
                            cp.get_default_pinned_memory_pool().free_all_blocks()
                        except Exception:
                            pass

                    if "out of memory" not in str(gpu_err).lower():
                        USE_GPU = False
                    edges_cpu = _sobel_edge_detect(img_array, use_gpu=False)
                    enhanced_cpu = _contrast_enhance(img_array, use_gpu=False)
                    actual_device = "CPU (fallback)"
            else:
                edges_cpu = _sobel_edge_detect(img_array, use_gpu=False)
                enhanced_cpu = _contrast_enhance(img_array, use_gpu=False)
            
            elapsed = round(time.time() - start_time, 4)
            logger.info(f"[ImageStrategy] Processing completed on [{actual_device}] in {elapsed}s")
            
            # 6. Save both results
            base_name = os.path.basename(target_image_name)
            name_stem = os.path.splitext(base_name)[0]
            use_presigned_edges = should_use_presigned_upload(storage, put_urls.get("edges"))
            use_presigned_enhanced = should_use_presigned_upload(storage, put_urls.get("enhanced"))
            ext = ".png" if (use_presigned_edges or use_presigned_enhanced) else (os.path.splitext(base_name)[1] or ".jpg")
            
            edges_path = os.path.join(extract_dir, f"edges_{name_stem}{ext}")
            Image.fromarray(edges_cpu).save(edges_path)
            
            enhanced_path = os.path.join(extract_dir, f"enhanced_{name_stem}{ext}")
            Image.fromarray(enhanced_cpu).save(enhanced_path)
            
            # 7. Upload results back to MinIO (via presigned PUT when available)
            if use_presigned_edges:
                edges_key = f"{job_id}/results/{task_id}_edges_chunk_{chunk_index}.png"
                storage.upload_to_url(put_urls["edges"], edges_path)
                edges_url = f"minio://{bucket}/{edges_key}"
            else:
                edges_url = storage.upload_result(bucket, edges_path, f"{job_id}/results/{task_id}_edges_{base_name}")

            if use_presigned_enhanced:
                enhanced_key = f"{job_id}/results/{task_id}_enhanced_chunk_{chunk_index}.png"
                storage.upload_to_url(put_urls["enhanced"], enhanced_path)
                enhanced_url = f"minio://{bucket}/{enhanced_key}"
            else:
                enhanced_url = storage.upload_result(bucket, enhanced_path, f"{job_id}/results/{task_id}_enhanced_{base_name}")
            
            logger.info(f"[ImageStrategy] Task {task_id} complete. Edges: {edges_url}, Enhanced: {enhanced_url}")
            
            return {
                "task_id": task_id,
                "status": "success",
                "device": actual_device,
                "processing_time": elapsed,
                "edges_url": edges_url,
                "enhanced_url": enhanced_url,
            }
        finally:
            if os.path.exists(local_zip_path):
                try:
                    os.remove(local_zip_path)
                except Exception:
                    pass
            shutil.rmtree(extract_dir, ignore_errors=True)
