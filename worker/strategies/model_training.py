import gc
import json
import logging
import os
import shutil
import tempfile
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from storage import (
    should_use_presigned_download,
    should_use_presigned_upload,
    storage,
)

from strategies.ast_sandbox import (
    ASTSecurityError,
    build_restricted_globals,
    validate_custom_model_ast,
)
from strategies.nn_presets import (
    _is_safe_zip_member,
    build_preset_model,
    load_preset_tensors,
)

logger = logging.getLogger(__name__)


def _is_oom_error(exc: BaseException) -> bool:
    """Return True if an exception represents a CUDA out-of-memory failure."""
    cuda_oom_cls = getattr(torch.cuda, "OutOfMemoryError", None)
    if cuda_oom_cls is not None and isinstance(exc, cuda_oom_cls):
        return True
    torch_oom_cls = getattr(torch, "OutOfMemoryError", None)
    if torch_oom_cls is not None and isinstance(exc, torch_oom_cls):
        return True
    return "out of memory" in str(exc).lower()


def _cleanup_cuda_memory() -> None:
    """Force garbage collection and empty PyTorch CUDA cache if available."""
    gc.collect()
    if torch.cuda.is_available():
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass


class ModelTrainingStrategy:
    """PyTorch preset and AST-sandboxed custom FedAvg local training strategy."""

    @staticmethod
    def _parse_minio_url(minio_url: str) -> Tuple[str, str]:
        """Split a minio://bucket/key URL into (bucket, object_key)."""
        if not minio_url or not str(minio_url).startswith("minio://"):
            raise ValueError(f"Invalid MinIO URL format: {minio_url}")
        stripped = str(minio_url)[len("minio://") :]
        parts = stripped.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"Malformed MinIO URL: {minio_url}")
        return parts[0], parts[1]

    @staticmethod
    def _get_s3_client():
        """Delegate S3 client lookup to worker.storage.storage._get_s3()."""
        return storage._get_s3()

    @staticmethod
    def _is_safe_zip_member(member_name: str) -> bool:
        """Validate that a ZIP member path is relative and free of traversal."""
        return _is_safe_zip_member(member_name)

    @staticmethod
    def _extract_zip_shard(local_zip_path: str, shard_dir: str) -> List[Dict[str, str]]:
        """Safely validate, extract, and index a .zip shard for training."""
        os.makedirs(shard_dir, exist_ok=True)
        shard_files: List[Dict[str, str]] = []
        with zipfile.ZipFile(local_zip_path, "r") as zf:
            infos = zf.infolist()
            for info in infos:
                if not ModelTrainingStrategy._is_safe_zip_member(info.filename):
                    raise ValueError(f"Unsafe ZIP path detected: {info.filename}")
            zf.extractall(shard_dir)

        for root, _, files in sorted(os.walk(shard_dir)):
            for fname in sorted(files):
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, shard_dir).replace("\\", "/")
                parts = rel_path.split("/")
                label = parts[-2] if len(parts) >= 2 else "default"
                shard_files.append(
                    {
                        "path": full_path,
                        "relative_path": rel_path,
                        "label": label,
                    }
                )
        return shard_files

    @staticmethod
    def _select_device(compute_mode: str) -> Tuple[torch.device, str]:
        """Resolve execution device honoring compute_mode, FORCE_CPU, and GPU_DEVICE_ID."""
        force_cpu = os.environ.get("FORCE_CPU", "").lower() in ("1", "true", "yes")
        if compute_mode == "cpu_only":
            return torch.device("cpu"), "CPU (forced by task)"

        if not force_cpu and torch.cuda.is_available() and torch.cuda.device_count() > 0:
            device_count = torch.cuda.device_count()
            device_id = int(os.environ.get("GPU_DEVICE_ID", "0"))
            if device_id >= device_count or device_id < 0:
                device_id = 0
            device = torch.device(f"cuda:{device_id}")
            device_name = torch.cuda.get_device_name(device_id)
            torch.cuda.reset_peak_memory_stats(device)
            return device, f"GPU ({device_name})"

        return torch.device("cpu"), "CPU"

    @staticmethod
    def _train_preset(
        preset: str,
        shard_input_path: str,
        preprocessor: Dict[str, Any],
        rules: Dict[str, Any],
        global_state: Optional[Dict[str, torch.Tensor]],
        device: torch.device,
        actual_device: str,
        compute_mode: str,
    ) -> Tuple[nn.Module, Optional[torch.optim.Optimizer], Dict[str, Any], torch.device, str]:
        """Train a built-in NN preset with OOM batch-size halving and CPU fallback."""
        clean_preset = str(preset or preprocessor.get("preset") or "tabular_classifier").strip().lower()
        x_tensor, y_tensor = load_preset_tensors(clean_preset, shard_input_path, preprocessor)
        sample_count = int(x_tensor.shape[0])

        local_epochs = max(1, int(rules.get("local_epochs", 2)))
        requested_batch = max(1, int(rules.get("batch_size", 32)))
        learning_rate = float(rules.get("learning_rate", 0.001))
        is_regression = clean_preset == "tabular_regressor"

        current_batch_size = max(1, min(requested_batch, sample_count))
        active_device = device
        active_device_label = actual_device
        model: Optional[nn.Module] = None
        optimizer: Optional[torch.optim.Optimizer] = None

        while True:
            try:
                model = build_preset_model(clean_preset, preprocessor)
                if global_state is not None:
                    model.load_state_dict(global_state, strict=True)
                model.to(active_device)
                model.train()

                optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
                criterion: nn.Module = nn.MSELoss() if is_regression else nn.CrossEntropyLoss()
                loader = DataLoader(
                    TensorDataset(x_tensor, y_tensor),
                    batch_size=max(1, current_batch_size),
                    shuffle=True,
                )

                final_loss = 0.0
                final_accuracy: Optional[float] = None if is_regression else 0.0

                for _ in range(local_epochs):
                    epoch_loss = 0.0
                    correct = 0
                    seen = 0
                    for xb, yb in loader:
                        xb = xb.to(active_device)
                        yb = yb.to(active_device)
                        optimizer.zero_grad()
                        outputs = model(xb)
                        loss_tensor = criterion(outputs, yb)
                        loss_tensor.backward()
                        optimizer.step()

                        bsz = int(xb.shape[0])
                        epoch_loss += float(loss_tensor.item()) * bsz
                        if not is_regression:
                            correct += int((outputs.argmax(dim=1) == yb).sum().item())
                        seen += bsz

                    final_loss = epoch_loss / max(1, seen)
                    if not is_regression:
                        final_accuracy = correct / max(1, seen)

                metrics = {
                    "sample_count": sample_count,
                    "loss": round(float(final_loss), 6),
                    "accuracy": None if final_accuracy is None else round(float(final_accuracy), 6),
                    "val_loss": None,
                    "val_accuracy": None,
                }
                return model, optimizer, metrics, active_device, active_device_label

            except RuntimeError as exc:
                if not _is_oom_error(exc):
                    raise
                logger.warning(
                    "[ModelTrainingStrategy] OOM in preset '%s' at batch_size=%d on %s: %s",
                    clean_preset,
                    current_batch_size,
                    active_device,
                    exc,
                )
                model = None
                optimizer = None
                _cleanup_cuda_memory()

                if active_device.type == "cuda" and current_batch_size > 4:
                    current_batch_size = max(4, current_batch_size // 2)
                    continue
                if active_device.type == "cuda" and compute_mode != "gpu_only":
                    active_device = torch.device("cpu")
                    active_device_label = "CPU (fallback)"
                    current_batch_size = max(1, min(requested_batch, sample_count))
                    continue
                raise

    @staticmethod
    def _train_custom(
        source_code: str,
        work_dir: str,
        shard_input_path: str,
        shard_files: List[Dict[str, str]],
        preprocessor: Dict[str, Any],
        rules: Dict[str, Any],
        round_num: int,
        chunk_index: int,
        global_state: Optional[Dict[str, torch.Tensor]],
        device: torch.device,
        actual_device: str,
        compute_mode: str,
    ) -> Tuple[nn.Module, Dict[str, Any], torch.device, str]:
        """Validate and execute custom model.py inside the restricted AST sandbox."""
        validate_custom_model_ast(source_code)
        safe_globals = build_restricted_globals(work_dir)
        compiled = compile(source_code, "<custom_model.py>", "exec")
        exec(compiled, safe_globals)

        build_fn = safe_globals.get("build_model")
        train_fn = safe_globals.get("train_shard")
        if not callable(build_fn) or not callable(train_fn):
            raise ASTSecurityError(
                "Custom model.py must define callable build_model(config) and train_shard(model, shard_path, config, device)."
            )

        base_config: Dict[str, Any] = {
            **preprocessor,
            **rules,
            "round": round_num,
            "chunk_index": chunk_index,
            "shard_files": shard_files,
        }
        current_batch_size = max(1, int(base_config.get("batch_size", 32)))
        active_device = device
        active_device_label = actual_device
        model: Optional[nn.Module] = None

        while True:
            run_config = {**base_config, "batch_size": current_batch_size}
            try:
                model = build_fn(run_config)
                if not isinstance(model, nn.Module):
                    raise TypeError("build_model(config) must return a torch.nn.Module instance.")

                if global_state is not None:
                    model.load_state_dict(global_state, strict=True)
                model.to(active_device)

                stats = train_fn(model, shard_input_path, run_config, active_device)
                if not isinstance(stats, dict):
                    raise ValueError("train_shard(...) must return a dictionary of training metrics.")

                sample_count = int(stats.get("sample_count") or len(shard_files) or 1)
                loss_raw = stats.get("loss")
                acc_raw = stats.get("accuracy")
                val_loss_raw = stats.get("val_loss")
                val_acc_raw = stats.get("val_accuracy")

                metrics = {
                    "sample_count": sample_count,
                    "loss": None if loss_raw is None else round(float(loss_raw), 6),
                    "accuracy": None if acc_raw is None else round(float(acc_raw), 6),
                    "val_loss": None if val_loss_raw is None else round(float(val_loss_raw), 6),
                    "val_accuracy": None if val_acc_raw is None else round(float(val_acc_raw), 6),
                }
                return model, metrics, active_device, active_device_label

            except RuntimeError as exc:
                if not _is_oom_error(exc):
                    raise
                logger.warning(
                    "[ModelTrainingStrategy] OOM in custom model at batch_size=%d on %s: %s",
                    current_batch_size,
                    active_device,
                    exc,
                )
                model = None
                _cleanup_cuda_memory()

                if active_device.type == "cuda" and current_batch_size > 4:
                    current_batch_size = max(4, current_batch_size // 2)
                    continue
                if active_device.type == "cuda" and compute_mode != "gpu_only":
                    active_device = torch.device("cpu")
                    active_device_label = "CPU (fallback)"
                    current_batch_size = max(1, int(base_config.get("batch_size", 32)))
                    continue
                raise

    @staticmethod
    def execute(task_payload: dict) -> dict:
        """Download shard + round state, execute local PyTorch training, and upload artifacts."""
        task_id = str(task_payload.get("task_id") or "unknown")
        job_id = str(task_payload.get("job_id") or "unknown")
        chunk_index = int(task_payload.get("chunk_index", 0))
        round_num = int(task_payload.get("round", 1))
        raw_data_url = str(task_payload.get("raw_data_url") or "")
        compute_mode = str(task_payload.get("compute_mode") or "gpu_only").strip().lower()
        rules = dict(task_payload.get("rules") or {})
        training_mode = str(
            task_payload.get("training_mode") or rules.get("training_mode") or "preset"
        ).strip().lower()
        preset = task_payload.get("preset") or rules.get("preset")
        preprocessor_url = task_payload.get("preprocessor_url")
        custom_model_url = task_payload.get("custom_model_url")
        global_weights_url = task_payload.get("global_weights_url")
        raw_data_get_url = task_payload.get("raw_data_get_url")
        preprocessor_get_url = task_payload.get("preprocessor_get_url")
        custom_model_get_url = task_payload.get("custom_model_get_url")
        global_weights_get_url = task_payload.get("global_weights_get_url")
        put_urls = task_payload.get("result_put_urls") or {}

        work_dir = os.path.join(
            tempfile.gettempdir(), "daemon_worker", f"{task_id}_r{round_num}"
        )
        shutil.rmtree(work_dir, ignore_errors=True)
        os.makedirs(work_dir, exist_ok=True)

        model: Optional[nn.Module] = None
        optimizer: Optional[torch.optim.Optimizer] = None
        s3_mocked = ModelTrainingStrategy._get_s3_client is not _DEFAULT_GET_S3_CLIENT
        s3_client = None

        def _get_s3():
            nonlocal s3_client
            if s3_client is None:
                s3_client = ModelTrainingStrategy._get_s3_client()
            return s3_client

        def _fetch_artifact(get_url: Optional[str], minio_url: Optional[str], local_path: str) -> None:
            if not s3_mocked and should_use_presigned_download(storage, get_url):
                storage.download_from_url(str(get_url), local_path)
            else:
                bkt, obj_key = ModelTrainingStrategy._parse_minio_url(str(minio_url))
                _get_s3().download_file(bkt, obj_key, local_path)

        try:
            if raw_data_url.startswith("minio://"):
                raw_bucket, raw_key = ModelTrainingStrategy._parse_minio_url(raw_data_url)
                raw_ext = os.path.splitext(raw_key)[1].lower() or ".dat"
            elif not s3_mocked and should_use_presigned_download(storage, raw_data_get_url):
                raw_bucket = os.environ.get("MINIO_BUCKET", "daemon-jobs")
                url_path = str(raw_data_get_url).split("?", 1)[0]
                raw_ext = os.path.splitext(url_path)[1].lower() or ".dat"
            else:
                raise ValueError(f"Invalid MinIO URL format: {raw_data_url}")

            local_shard_path = os.path.join(work_dir, f"shard_{chunk_index}{raw_ext}")
            _fetch_artifact(raw_data_get_url, raw_data_url, local_shard_path)

            preprocessor: Dict[str, Any] = {}
            if preprocessor_url or preprocessor_get_url:
                local_preproc_path = os.path.join(work_dir, "preprocessor.json")
                _fetch_artifact(preprocessor_get_url, preprocessor_url, local_preproc_path)
                with open(local_preproc_path, "r", encoding="utf-8") as pf:
                    loaded_preproc = json.load(pf)
                    if isinstance(loaded_preproc, dict):
                        preprocessor = loaded_preproc

            source_code = ""
            if training_mode == "custom":
                if not custom_model_url and not custom_model_get_url:
                    raise ValueError("custom_model_url is required when training_mode == 'custom'.")
                local_model_path = os.path.join(work_dir, "model.py")
                _fetch_artifact(custom_model_get_url, custom_model_url, local_model_path)
                with open(local_model_path, "r", encoding="utf-8") as mf:
                    source_code = mf.read()

            global_state: Optional[Dict[str, torch.Tensor]] = None
            if global_weights_url or global_weights_get_url:
                local_weights_in = os.path.join(work_dir, "global_model.pt")
                _fetch_artifact(global_weights_get_url, global_weights_url, local_weights_in)
                loaded_state = torch.load(local_weights_in, map_location="cpu", weights_only=True)
                if not isinstance(loaded_state, dict):
                    raise ValueError("Downloaded global weights checkpoint is not a state_dict dict.")
                global_state = loaded_state

            shard_files: List[Dict[str, str]] = []
            shard_input_path = local_shard_path
            if raw_ext == ".zip":
                shard_dir = os.path.join(work_dir, "shard_dir")
                shard_files = ModelTrainingStrategy._extract_zip_shard(local_shard_path, shard_dir)
                shard_input_path = shard_dir

            device, actual_device = ModelTrainingStrategy._select_device(compute_mode)
            logger.info(
                "[ModelTrainingStrategy] Training task %s (job=%s, round=%d, mode=%s) on %s",
                task_id,
                job_id,
                round_num,
                training_mode,
                actual_device,
            )

            start_time = time.time()
            if training_mode == "custom":
                model, metrics, active_device, actual_device = ModelTrainingStrategy._train_custom(
                    source_code=source_code,
                    work_dir=work_dir,
                    shard_input_path=shard_input_path,
                    shard_files=shard_files,
                    preprocessor=preprocessor,
                    rules=rules,
                    round_num=round_num,
                    chunk_index=chunk_index,
                    global_state=global_state,
                    device=device,
                    actual_device=actual_device,
                    compute_mode=compute_mode,
                )
            else:
                model, optimizer, metrics, active_device, actual_device = ModelTrainingStrategy._train_preset(
                    preset=str(preset or preprocessor.get("preset") or "tabular_classifier"),
                    shard_input_path=shard_input_path,
                    preprocessor=preprocessor,
                    rules=rules,
                    global_state=global_state,
                    device=device,
                    actual_device=actual_device,
                    compute_mode=compute_mode,
                )

            elapsed = round(time.time() - start_time, 3)

            peak_vram_mb = 0.0
            if active_device.type == "cuda" and torch.cuda.is_available():
                peak_vram_mb = round(
                    torch.cuda.max_memory_allocated(active_device) / (1024 ** 2), 2
                )

            cpu_state_dict = {
                key: tensor.detach().cpu().clone()
                for key, tensor in model.state_dict().items()
            }

            local_weights_out = os.path.join(work_dir, f"weights_chunk_{chunk_index}.pt")
            torch.save(cpu_state_dict, local_weights_out)

            metrics_payload = {
                "task_id": task_id,
                "job_id": job_id,
                "round": round_num,
                "chunk_index": chunk_index,
                "sample_count": metrics["sample_count"],
                "loss": metrics["loss"],
                "accuracy": metrics["accuracy"],
                "val_loss": metrics["val_loss"],
                "val_accuracy": metrics["val_accuracy"],
                "duration_seconds": elapsed,
                "device": actual_device,
                "peak_vram_mb": peak_vram_mb,
            }
            local_metrics_out = os.path.join(work_dir, f"metrics_chunk_{chunk_index}.json")
            with open(local_metrics_out, "w", encoding="utf-8") as mf:
                json.dump(metrics_payload, mf, indent=2)

            weights_key = f"{job_id}/rounds/round_{round_num}/weights_chunk_{chunk_index}.pt"
            metrics_key = f"{job_id}/rounds/round_{round_num}/metrics_chunk_{chunk_index}.json"
            if not s3_mocked and should_use_presigned_upload(storage, put_urls.get("weights")):
                storage.upload_to_url(put_urls["weights"], local_weights_out)
            else:
                _get_s3().upload_file(local_weights_out, raw_bucket, weights_key)

            if not s3_mocked and should_use_presigned_upload(storage, put_urls.get("metrics")):
                storage.upload_to_url(put_urls["metrics"], local_metrics_out)
            else:
                _get_s3().upload_file(local_metrics_out, raw_bucket, metrics_key)

            logger.info(
                "[ModelTrainingStrategy] Round %d chunk %d complete on [%s] in %ss (samples=%s, loss=%s, acc=%s)",
                round_num,
                chunk_index,
                actual_device,
                elapsed,
                metrics["sample_count"],
                metrics["loss"],
                metrics["accuracy"],
            )

            return {
                "task_id": task_id,
                "status": "success",
                "round": round_num,
                "device": actual_device,
                "sample_count": metrics["sample_count"],
                "loss": metrics["loss"],
                "accuracy": metrics["accuracy"],
                "val_loss": metrics["val_loss"],
                "val_accuracy": metrics["val_accuracy"],
                "peak_vram_mb": peak_vram_mb,
                "duration": elapsed,
                "weights_url": f"minio://{raw_bucket}/{weights_key}",
                "metrics_url": f"minio://{raw_bucket}/{metrics_key}",
            }

        finally:
            model = None
            optimizer = None
            _cleanup_cuda_memory()
            shutil.rmtree(work_dir, ignore_errors=True)


_DEFAULT_GET_S3_CLIENT = ModelTrainingStrategy._get_s3_client
