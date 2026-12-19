from datetime import datetime, timezone
import io
import json
import logging
import os
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import torch

from core.nn_presets import build_preset_model, evaluate_preset_model
from services.storage import storage

logger = logging.getLogger(__name__)


def _parse_minio_object_key(minio_url: str) -> str:
    """Extract the object key from a minio://bucket/key URL or return raw key."""
    text = str(minio_url or "").strip()
    if text.startswith("minio://"):
        stripped = text[len("minio://") :]
        parts = stripped.split("/", 1)
        if len(parts) == 2 and parts[1]:
            return parts[1]
    return text


def fedavg_state_dicts(
    checkpoints: List[Tuple[int, Dict[str, torch.Tensor]]],
) -> Dict[str, torch.Tensor]:
    """Compute sample-count-weighted FedAvg over PyTorch state_dicts.

    Accumulates floating-point tensors in float32 on CPU and casts back to
    each reference tensor's dtype. Non-floating buffers (such as int64
    num_batches_tracked or bool masks) are cloned cleanly without float casts.
    """
    if not checkpoints:
        raise ValueError("fedavg_state_dicts requires at least one checkpoint.")

    total_samples = sum(max(0, int(n)) for n, _ in checkpoints)
    if total_samples <= 0:
        weights = [1.0 / len(checkpoints)] * len(checkpoints)
    else:
        weights = [max(0, int(n)) / total_samples for n, _ in checkpoints]

    first_sd = checkpoints[0][1]
    expected_keys = set(first_sd.keys())
    for idx, (_, sd) in enumerate(checkpoints[1:], start=1):
        if set(sd.keys()) != expected_keys:
            raise ValueError(
                f"Checkpoint {idx} state_dict keys do not match reference checkpoint keys."
            )

    averaged: Dict[str, torch.Tensor] = {}
    for key, ref_tensor in first_sd.items():
        if ref_tensor.is_floating_point():
            acc = torch.zeros_like(ref_tensor, dtype=torch.float32, device="cpu")
            for w, (_, sd) in zip(weights, checkpoints):
                tensor_k = sd[key]
                if tensor_k.shape != ref_tensor.shape:
                    raise ValueError(
                        f"Tensor shape mismatch for '{key}': {tensor_k.shape} vs {ref_tensor.shape}"
                    )
                acc += float(w) * tensor_k.detach().to(dtype=torch.float32, device="cpu")
            averaged[key] = acc.to(dtype=ref_tensor.dtype)
        else:
            averaged[key] = ref_tensor.detach().cpu().clone()

    return averaged


def _weighted_metric(
    metrics_list: List[Dict[str, Any]],
    field: str,
) -> Optional[float]:
    """Compute sample-weighted average of a numeric metric field across shards."""
    pairs: List[Tuple[int, float]] = []
    for item in metrics_list:
        val = item.get(field)
        if val is None:
            continue
        try:
            num_val = float(val)
        except (TypeError, ValueError):
            continue
        sample_count = max(0, int(item.get("sample_count") or 0))
        pairs.append((sample_count, num_val))

    if not pairs:
        return None

    total_weight = sum(w for w, _ in pairs)
    if total_weight <= 0:
        return round(sum(v for _, v in pairs) / len(pairs), 6)
    return round(sum(w * v for w, v in pairs) / total_weight, 6)


class FedAvgCoordinator:
    """Master-side FedAvg round checkpoint aggregator and preset validation evaluator."""

    @staticmethod
    def aggregate_round(job: Dict[str, Any], round_num: int) -> Dict[str, Any]:
        """Aggregate surviving shard checkpoints for round_num and evaluate global model."""
        job_id = str(job.get("job_id") or "")
        shards_per_round = int(
            job.get("shards_per_round")
            or len(job.get("shard_manifest_template") or [])
            or 1
        )

        checkpoints: List[Tuple[int, Dict[str, torch.Tensor]]] = []
        metrics_list: List[Dict[str, Any]] = []
        devices: List[str] = []
        durations: List[float] = []

        for shard_idx in range(shards_per_round):
            weights_key = f"{job_id}/rounds/round_{round_num}/weights_chunk_{shard_idx}.pt"
            metrics_key = f"{job_id}/rounds/round_{round_num}/metrics_chunk_{shard_idx}.json"

            try:
                raw_weights = storage.download_file(weights_key)
            except Exception as exc:
                logger.warning(
                    "[FedAvgCoordinator] Missing weights for %s round %d shard %d: %s",
                    job_id,
                    round_num,
                    shard_idx,
                    exc,
                )
                continue

            loaded_sd = torch.load(
                io.BytesIO(raw_weights),
                map_location="cpu",
                weights_only=True,
            )
            if not isinstance(loaded_sd, dict):
                raise ValueError(
                    f"Invalid checkpoint object in {weights_key}: expected state_dict dict."
                )

            shard_metrics: Dict[str, Any] = {"sample_count": 1}
            try:
                raw_metrics = storage.download_file(metrics_key)
                parsed_metrics = json.loads(raw_metrics.decode("utf-8"))
                if isinstance(parsed_metrics, dict):
                    shard_metrics = parsed_metrics
            except Exception as exc:
                logger.warning(
                    "[FedAvgCoordinator] Missing metrics for %s round %d shard %d: %s",
                    job_id,
                    round_num,
                    shard_idx,
                    exc,
                )

            sample_count = max(0, int(shard_metrics.get("sample_count") or 0))
            checkpoints.append((sample_count, loaded_sd))
            metrics_list.append(shard_metrics)

            dev = shard_metrics.get("device")
            if dev and dev not in devices:
                devices.append(str(dev))

            dur = shard_metrics.get("duration_seconds")
            if dur is not None:
                try:
                    durations.append(float(dur))
                except (TypeError, ValueError):
                    pass

        if not checkpoints:
            raise RuntimeError(
                f"No surviving shard checkpoints found for job {job_id} round {round_num}."
            )

        averaged_sd = fedavg_state_dicts(checkpoints)
        out_buf = io.BytesIO()
        torch.save(averaged_sd, out_buf)
        global_key = f"{job_id}/rounds/round_{round_num}/global_model.pt"
        global_weights_url = storage.upload_bytes(
            out_buf.getvalue(),
            global_key,
            content_type="application/octet-stream",
        )

        total_samples = sum(max(0, int(m.get("sample_count") or 0)) for m in metrics_list)
        train_loss = _weighted_metric(metrics_list, "loss")
        train_accuracy = _weighted_metric(metrics_list, "accuracy")
        avg_shard_time_s = (
            round(sum(durations) / len(durations), 3) if durations else None
        )

        training_mode = str(
            job.get("training_mode")
            or (job.get("rules") or {}).get("training_mode")
            or "preset"
        ).strip().lower()
        preprocessor_url = job.get("preprocessor_url")
        val_split_url = job.get("val_split_url")
        preset = job.get("preset") or (job.get("rules") or {}).get("preset")

        val_loss: Optional[float] = None
        val_accuracy: Optional[float] = None
        val_rmse: Optional[float] = None

        if training_mode != "custom" and preprocessor_url and val_split_url:
            temp_dir = tempfile.mkdtemp(prefix=f"daemon_fedavg_eval_{job_id}_r{round_num}_")
            try:
                preproc_bytes = storage.download_file(
                    _parse_minio_object_key(str(preprocessor_url))
                )
                preprocessor = json.loads(preproc_bytes.decode("utf-8"))

                val_key = _parse_minio_object_key(str(val_split_url))
                val_ext = os.path.splitext(val_key)[1] or ".csv"
                local_val_path = os.path.join(temp_dir, f"val_split{val_ext}")
                with open(local_val_path, "wb") as vf:
                    vf.write(storage.download_file(val_key))

                resolved_preset = str(
                    preset or preprocessor.get("preset") or "tabular_classifier"
                )
                model = build_preset_model(resolved_preset, preprocessor)
                model.load_state_dict(averaged_sd, strict=True)
                eval_metrics = evaluate_preset_model(
                    model=model,
                    preset=resolved_preset,
                    val_path=local_val_path,
                    preprocessor=preprocessor,
                    device="cpu",
                )
                val_loss = eval_metrics.get("val_loss")
                val_accuracy = eval_metrics.get("val_accuracy")
                val_rmse = eval_metrics.get("val_rmse")
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)
        else:
            val_loss = _weighted_metric(metrics_list, "val_loss")
            val_accuracy = _weighted_metric(metrics_list, "val_accuracy")

        round_entry = {
            "round": round_num,
            "train_loss": train_loss,
            "train_accuracy": train_accuracy,
            "val_loss": val_loss,
            "val_accuracy": val_accuracy,
            "val_rmse": val_rmse,
            "samples": total_samples,
            "shards_succeeded": len(checkpoints),
            "avg_shard_time_s": avg_shard_time_s,
            "devices": devices,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }

        logger.info(
            "[FedAvgCoordinator] Job %s round %d aggregated (%d shards, val_loss=%s, val_acc=%s)",
            job_id,
            round_num,
            len(checkpoints),
            val_loss,
            val_accuracy,
        )

        return {
            "global_weights_url": global_weights_url,
            "round_entry": round_entry,
        }
