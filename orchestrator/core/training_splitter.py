from collections import Counter, defaultdict
import csv
import gc
import io
import json
import logging
import math
import os
import posixpath
import re
import uuid
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from services.storage import attach_presigned_urls, storage

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
TEXT_EXTENSIONS: Tuple[str, ...] = (".jsonl", ".ndjson", ".txt")
TEXT_FIELD_CANDIDATES: Tuple[str, ...] = (
    "text",
    "content",
    "body",
    "document",
    "raw_text",
    "passage",
)
LABEL_FIELD_CANDIDATES: Tuple[str, ...] = (
    "label",
    "target",
    "category",
    "class",
    "y",
)
TOKEN_REGEX = re.compile(r"[a-z0-9']+")

DEFAULT_TRAINING_RULES: Dict[str, Any] = {
    "training_mode": "preset",
    "preset": "tabular_classifier",
    "target_column": None,
    "text_field": None,
    "label_field": None,
    "rounds": 5,
    "local_epochs": 2,
    "batch_size": 32,
    "learning_rate": 0.001,
    "val_split_ratio": 0.15,
}

STARTER_MODEL_PY = '''import csv
import json
from typing import Any, Dict, List

from PIL import Image
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset


class CustomNet(nn.Module):
    """Example custom PyTorch model compatible with DaeMon FedAvg."""

    def __init__(self, input_dim: int, num_classes: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, 64),
            nn.LayerNorm(64),
            nn.ReLU(),
            nn.Linear(64, num_classes),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


def build_model(config: Dict[str, Any]) -> nn.Module:
    """Create and return your PyTorch nn.Module from preprocessor config."""
    if config.get("image_size"):
        num_classes = max(2, int(config.get("num_classes") or 2))
        return nn.Sequential(
            nn.Conv2d(3, 16, kernel_size=3, padding=1),
            nn.GroupNorm(4, 16),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d((1, 1)),
            nn.Flatten(),
            nn.Linear(16, num_classes),
        )
    input_dim = max(1, int(config.get("input_dim") or 8))
    num_classes = max(2, int(config.get("num_classes") or 2))
    return CustomNet(input_dim=input_dim, num_classes=num_classes)


def _encode_csv_shard(shard_path: str, config: Dict[str, Any]) -> tuple:
    numeric_cols: List[str] = list(config.get("numeric_columns") or [])
    cat_cols: List[str] = list(config.get("categorical_columns") or [])
    num_stats: Dict[str, Any] = config.get("num_stats") or {}
    cat_vocabs: Dict[str, Any] = config.get("cat_vocabs") or {}
    class_to_idx: Dict[str, int] = config.get("class_to_idx") or {}
    target_col = config.get("target_column")
    input_dim = max(1, int(config.get("input_dim") or 8))

    xs: List[List[float]] = []
    ys: List[int] = []
    with open(shard_path, "r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        resolved_target = target_col if target_col in fields else (fields[-1] if fields else "")
        if not numeric_cols and not cat_cols and fields:
            numeric_cols = [c for c in fields if c != resolved_target]

        for row in reader:
            raw_y = (row.get(resolved_target) or "").strip()
            if not raw_y:
                continue
            if class_to_idx:
                if raw_y not in class_to_idx:
                    continue
                ys.append(int(class_to_idx[raw_y]))
            else:
                ys.append(int(float(raw_y)))

            vec: List[float] = []
            for col in numeric_cols:
                stats = num_stats.get(col) or {}
                mean_v = float(stats.get("mean", 0.0))
                std_v = float(stats.get("std", 1.0)) or 1.0
                raw_v = (row.get(col) or "").strip()
                val = float(raw_v) if raw_v else float(stats.get("fill", 0.0))
                vec.append((val - mean_v) / std_v)

            for col in cat_cols:
                vocab = cat_vocabs.get(col) or {"<UNK>": 0}
                one_hot = [0.0] * max(1, len(vocab))
                idx = int(vocab.get((row.get(col) or "").strip(), vocab.get("<UNK>", 0)))
                if 0 <= idx < len(one_hot):
                    one_hot[idx] = 1.0
                vec.extend(one_hot)

            if len(vec) < input_dim:
                vec.extend([0.0] * (input_dim - len(vec)))
            xs.append(vec[:input_dim])

    return torch.tensor(xs, dtype=torch.float32), torch.tensor(ys, dtype=torch.long)


def _encode_jsonl_shard(shard_path: str, config: Dict[str, Any]) -> tuple:
    class_to_idx: Dict[str, int] = config.get("class_to_idx") or {}
    vocab: Dict[str, int] = config.get("vocab") or {}
    text_field = config.get("text_field") or "text"
    label_field = config.get("label_field") or "label"
    input_dim = max(1, int(config.get("input_dim") or 8))

    xs: List[List[float]] = []
    ys: List[int] = []
    with open(shard_path, "r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            rec = json.loads(stripped)
            txt = str(rec.get(text_field) or rec.get("text") or "")
            lbl = str(rec.get(label_field) or rec.get("label") or "").strip()
            if lbl not in class_to_idx:
                continue
            vec = [0.0] * input_dim
            for tok in txt.lower().split():
                tid = int(vocab.get(tok, 1))
                vec[tid % input_dim] += 1.0
            xs.append(vec)
            ys.append(int(class_to_idx[lbl]))

    return torch.tensor(xs, dtype=torch.float32), torch.tensor(ys, dtype=torch.long)


def _encode_image_shard(config: Dict[str, Any]) -> tuple:
    class_to_idx: Dict[str, int] = config.get("class_to_idx") or {}
    image_size = int(config.get("image_size") or 32)
    xs: List[torch.Tensor] = []
    ys: List[int] = []
    for item in config.get("shard_files") or []:
        lbl = str(item.get("label") or "")
        if lbl not in class_to_idx:
            continue
        with open(item["path"], "rb") as fh:
            img = Image.open(fh).convert("RGB").resize((image_size, image_size))
            raw = list(img.getdata())
        flat = torch.tensor(raw, dtype=torch.float32) / 255.0
        chw = flat.view(image_size, image_size, 3).permute(2, 0, 1)
        xs.append(chw)
        ys.append(int(class_to_idx[lbl]))
    return torch.stack(xs, dim=0), torch.tensor(ys, dtype=torch.long)


def train_shard(
    model: nn.Module,
    shard_path: str,
    config: Dict[str, Any],
    device: torch.device,
) -> Dict[str, Any]:
    """Train model in-place for config['local_epochs'] on shard_path."""
    if config.get("shard_files"):
        x_tensor, y_tensor = _encode_image_shard(config)
    elif shard_path.lower().endswith((".jsonl", ".ndjson")):
        x_tensor, y_tensor = _encode_jsonl_shard(shard_path, config)
    else:
        x_tensor, y_tensor = _encode_csv_shard(shard_path, config)

    sample_count = int(x_tensor.shape[0])
    batch_size = max(1, int(config.get("batch_size") or 32))
    local_epochs = max(1, int(config.get("local_epochs") or 2))
    learning_rate = float(config.get("learning_rate") or 0.001)

    loader = DataLoader(TensorDataset(x_tensor, y_tensor), batch_size=batch_size, shuffle=True)
    optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
    criterion = nn.CrossEntropyLoss()

    model.to(device)
    model.train()

    final_loss = 0.0
    correct = 0
    seen = 0

    for _ in range(local_epochs):
        epoch_loss = 0.0
        correct = 0
        seen = 0
        for xb, yb in loader:
            xb = xb.to(device)
            yb = yb.to(device)
            optimizer.zero_grad()
            logits = model(xb)
            loss = criterion(logits, yb)
            loss.backward()
            optimizer.step()
            bsz = int(xb.shape[0])
            epoch_loss += float(loss.item()) * bsz
            correct += int((logits.argmax(dim=1) == yb).sum().item())
            seen += bsz
        final_loss = epoch_loss / max(1, seen)

    return {
        "sample_count": sample_count,
        "loss": round(final_loss, 6),
        "accuracy": round(correct / max(1, seen), 6),
    }
'''


def _parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _stratified_split_and_shard(
    items: List[Any],
    labels: Optional[List[str]],
    val_split_ratio: float,
    split_count: int,
) -> Tuple[List[Any], List[List[Any]]]:
    """Hold out stratified val_split and round-robin distribute remaining items into K shards."""
    total = len(items)
    if total == 0:
        raise ValueError("Uploaded dataset contains zero valid samples.")

    val_items: List[Any] = []
    train_pool: List[Tuple[str, Any]] = []

    if labels is not None:
        grouped: Dict[str, List[Any]] = defaultdict(list)
        for item, lbl in zip(items, labels):
            grouped[lbl].append(item)

        for lbl in sorted(grouped.keys()):
            group = grouped[lbl]
            if len(group) >= 2:
                val_n = min(len(group) - 1, max(1, round(len(group) * val_split_ratio)))
                val_items.extend(group[:val_n])
                for item in group[val_n:]:
                    train_pool.append((lbl, item))
            else:
                train_pool.append((lbl, group[0]))

        if not val_items and len(train_pool) >= 2:
            _, moved = train_pool.pop(0)
            val_items.append(moved)

        # Interleave classes so round-robin shards receive balanced class mixes.
        by_class: Dict[str, List[Any]] = defaultdict(list)
        for lbl, item in train_pool:
            by_class[lbl].append(item)
        ordered_train: List[Any] = []
        class_keys = sorted(by_class.keys())
        max_len = max((len(by_class[k]) for k in class_keys), default=0)
        for idx in range(max_len):
            for k in class_keys:
                if idx < len(by_class[k]):
                    ordered_train.append(by_class[k][idx])
    else:
        val_n = min(total - 1, max(1, round(total * val_split_ratio))) if total >= 2 else 0
        stride = max(2, round(1.0 / max(0.05, val_split_ratio)))
        picked = set()
        if val_n > 0:
            for i in range(0, total, stride):
                if len(picked) >= val_n:
                    break
                picked.add(i)
            i = 0
            while len(picked) < val_n and i < total:
                if i not in picked:
                    picked.add(i)
                i += 1
        val_items = [items[i] for i in sorted(picked)]
        ordered_train = [items[i] for i in range(total) if i not in picked]

    if not ordered_train:
        raise ValueError("Dataset does not contain enough samples for training shards after validation holdout.")

    effective_splits = min(max(1, int(split_count)), len(ordered_train))
    shards: List[List[Any]] = [[] for _ in range(effective_splits)]
    for idx, item in enumerate(ordered_train):
        shards[idx % effective_splits].append(item)

    return val_items, shards


class TrainingSplitter:
    """Global preprocessor fitter and dataset shard partitioner for FedAvg model training."""

    @staticmethod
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

    @staticmethod
    def _resolve_preset(
        ext: str,
        training_mode: str,
        explicit_preset: Optional[str],
    ) -> Optional[str]:
        if explicit_preset:
            return str(explicit_preset).strip().lower()
        if training_mode == "custom":
            if ext == ".csv":
                return "tabular_classifier"
            if ext in TEXT_EXTENSIONS:
                return "text_classifier"
            if ext == ".zip":
                return "image_classifier"
            return None
        if ext == ".csv":
            return "tabular_classifier"
        if ext in TEXT_EXTENSIONS:
            return "text_classifier"
        if ext == ".zip":
            return "image_classifier"
        return "tabular_classifier"

    @staticmethod
    def _prepare_csv(
        job_id: str,
        file_path: str,
        split_count: int,
        rules: Dict[str, Any],
        preset: str,
    ) -> Tuple[Dict[str, Any], str, List[Tuple[str, int]]]:
        with open(file_path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = list(reader.fieldnames or [])
            if len(fieldnames) < 2:
                raise ValueError("Training CSV must include at least one feature column and one target column.")
            raw_rows = list(reader)

        if not raw_rows:
            raise ValueError("Uploaded CSV dataset contains zero data rows.")

        requested_target = rules.get("target_column")
        if requested_target:
            if requested_target not in fieldnames:
                raise ValueError(
                    f"Target column '{requested_target}' not found in CSV headers: {fieldnames}"
                )
            target_col = requested_target
        else:
            target_col = fieldnames[-1]

        feature_cols = [col for col in fieldnames if col != target_col]
        is_regression = preset == "tabular_regressor"

        valid_rows: List[Dict[str, str]] = []
        reg_targets: List[float] = []
        cls_labels: List[str] = []

        for row in raw_rows:
            raw_y = (row.get(target_col) or "").strip()
            if not raw_y:
                continue
            if is_regression:
                parsed_y = _parse_float(raw_y)
                if parsed_y is None:
                    continue
                reg_targets.append(parsed_y)
            else:
                cls_labels.append(raw_y)
            valid_rows.append(row)
        del raw_rows

        if not valid_rows:
            raise ValueError("Uploaded CSV dataset contains zero valid rows for the selected target column.")

        numeric_columns: List[str] = []
        categorical_columns: List[str] = []
        num_stats: Dict[str, Dict[str, float]] = {}
        cat_vocabs: Dict[str, Dict[str, int]] = {}

        for col in feature_cols:
            non_empty = [
                (row.get(col) or "").strip()
                for row in valid_rows
                if (row.get(col) or "").strip() != ""
            ]
            parsed_floats = [v for v in (_parse_float(s) for s in non_empty) if v is not None]

            if non_empty and (len(parsed_floats) / len(non_empty)) >= 0.8:
                numeric_columns.append(col)
                mean_val = sum(parsed_floats) / len(parsed_floats)
                variance = sum((x - mean_val) ** 2 for x in parsed_floats) / len(parsed_floats)
                std_val = math.sqrt(variance)
                if std_val < 1e-8:
                    std_val = 1.0
                num_stats[col] = {
                    "mean": round(mean_val, 8),
                    "std": round(std_val, 8),
                    "fill": round(mean_val, 8),
                }
            else:
                categorical_columns.append(col)
                counts = Counter(non_empty)
                top_vals = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:64]
                vocab: Dict[str, int] = {"<UNK>": 0}
                for val, _ in top_vals:
                    if val != "<UNK>":
                        vocab[val] = len(vocab)
                cat_vocabs[col] = vocab

        input_dim = len(numeric_columns) + sum(len(cat_vocabs[c]) for c in categorical_columns)
        preprocessor: Dict[str, Any] = {
            "preset": preset,
            "format": "csv",
            "target_column": target_col,
            "feature_columns": feature_cols,
            "numeric_columns": numeric_columns,
            "categorical_columns": categorical_columns,
            "num_stats": num_stats,
            "cat_vocabs": cat_vocabs,
            "input_dim": input_dim,
        }

        if is_regression:
            t_mean = sum(reg_targets) / len(reg_targets)
            t_var = sum((y - t_mean) ** 2 for y in reg_targets) / len(reg_targets)
            t_std = math.sqrt(t_var)
            if t_std < 1e-8:
                t_std = 1.0
            preprocessor["target_mean"] = round(t_mean, 8)
            preprocessor["target_std"] = round(t_std, 8)
            preprocessor["output_dim"] = 1
        else:
            classes = sorted(set(cls_labels))
            class_to_idx = {cls: i for i, cls in enumerate(classes)}
            idx_to_class = {str(i): cls for i, cls in enumerate(classes)}
            preprocessor["class_to_idx"] = class_to_idx
            preprocessor["idx_to_class"] = idx_to_class
            preprocessor["num_classes"] = len(classes)

        val_rows, shard_rows_list = _stratified_split_and_shard(
            valid_rows,
            None if is_regression else cls_labels,
            float(rules["val_split_ratio"]),
            split_count,
        )
        del valid_rows, cls_labels, reg_targets

        def _csv_bytes(rows_subset: List[Dict[str, str]]) -> bytes:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows_subset)
            return buf.getvalue().encode("utf-8")

        val_url = storage.upload_bytes(
            _csv_bytes(val_rows),
            f"{job_id}/dataset/val_split.csv",
            content_type="text/csv",
        )
        del val_rows

        shard_entries: List[Tuple[str, int]] = []
        for idx in range(len(shard_rows_list)):
            shard_rows = shard_rows_list[idx]
            row_count = len(shard_rows)
            shard_url = storage.upload_bytes(
                _csv_bytes(shard_rows),
                f"{job_id}/shards/chunk_{idx}.csv",
                content_type="text/csv",
            )
            shard_entries.append((shard_url, row_count))
            shard_rows_list[idx] = []

        gc.collect()
        return preprocessor, val_url, shard_entries

    @staticmethod
    def _parse_text_records(
        file_path: str,
        preferred_text_field: Optional[str],
        preferred_label_field: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], List[str], str, str]:
        ext = os.path.splitext(file_path)[1].lower()
        records: List[Dict[str, Any]] = []
        labels: List[str] = []
        resolved_text_key = preferred_text_field or "text"
        resolved_label_key = preferred_label_field or "label"

        with open(file_path, "r", encoding="utf-8-sig", errors="replace") as fh:
            if ext in (".jsonl", ".ndjson"):
                detected_text_key: Optional[str] = None
                detected_label_key: Optional[str] = None
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        parsed = json.loads(stripped)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(parsed, dict):
                        continue

                    t_key = None
                    if preferred_text_field and preferred_text_field in parsed:
                        t_key = preferred_text_field
                    else:
                        for cand in TEXT_FIELD_CANDIDATES:
                            if cand in parsed:
                                t_key = cand
                                break

                    l_key = None
                    if preferred_label_field and preferred_label_field in parsed:
                        l_key = preferred_label_field
                    else:
                        for cand in LABEL_FIELD_CANDIDATES:
                            if cand in parsed:
                                l_key = cand
                                break

                    if not t_key or not l_key:
                        continue
                    text_val = str(parsed.get(t_key) or "").strip()
                    label_val = str(parsed.get(l_key) or "").strip()
                    if not text_val or not label_val:
                        continue

                    if detected_text_key is None:
                        detected_text_key = t_key
                    if detected_label_key is None:
                        detected_label_key = l_key

                    rec = dict(parsed)
                    rec[detected_text_key] = text_val
                    rec[detected_label_key] = label_val
                    records.append(rec)
                    labels.append(label_val)

                if detected_text_key:
                    resolved_text_key = detected_text_key
                if detected_label_key:
                    resolved_label_key = detected_label_key
            else:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    text_val = ""
                    label_val = ""
                    if stripped.startswith("__label__"):
                        parts = stripped.split(None, 1)
                        if len(parts) == 2:
                            label_val = parts[0].replace("__label__", "", 1).strip()
                            text_val = parts[1].strip()
                    elif "\t" in stripped:
                        left, right = stripped.split("\t", 1)
                        if len(left.split()) <= 3 and len(right.split()) > len(left.split()):
                            label_val, text_val = left.strip(), right.strip()
                        else:
                            text_val, label_val = left.strip(), right.strip()

                    if text_val and label_val:
                        records.append({resolved_text_key: text_val, resolved_label_key: label_val})
                        labels.append(label_val)

        if not records:
            raise ValueError("Uploaded text dataset contains zero valid labeled records.")

        return records, labels, resolved_text_key, resolved_label_key

    @staticmethod
    def _prepare_text(
        job_id: str,
        file_path: str,
        split_count: int,
        rules: Dict[str, Any],
        preset: str,
    ) -> Tuple[Dict[str, Any], str, List[Tuple[str, int]]]:
        records, labels, text_field, label_field = TrainingSplitter._parse_text_records(
            file_path,
            rules.get("text_field"),
            rules.get("label_field"),
        )

        token_counts: Counter = Counter()
        for rec in records:
            token_counts.update(TOKEN_REGEX.findall(str(rec.get(text_field) or "").lower()))

        vocab: Dict[str, int] = {"<PAD>": 0, "<UNK>": 1}
        for tok, _ in sorted(token_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8190]:
            if tok not in vocab:
                vocab[tok] = len(vocab)

        classes = sorted(set(labels))
        class_to_idx = {cls: i for i, cls in enumerate(classes)}
        idx_to_class = {str(i): cls for i, cls in enumerate(classes)}

        preprocessor: Dict[str, Any] = {
            "preset": preset,
            "format": "jsonl",
            "text_field": text_field,
            "label_field": label_field,
            "vocab": vocab,
            "vocab_size": len(vocab),
            "max_seq_len": 128,
            "class_to_idx": class_to_idx,
            "idx_to_class": idx_to_class,
            "num_classes": len(classes),
        }

        val_records, shard_records_list = _stratified_split_and_shard(
            records,
            labels,
            float(rules["val_split_ratio"]),
            split_count,
        )
        del records, labels

        def _jsonl_bytes(recs: List[Dict[str, Any]]) -> bytes:
            return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs).encode("utf-8")

        val_url = storage.upload_bytes(
            _jsonl_bytes(val_records),
            f"{job_id}/dataset/val_split.jsonl",
            content_type="application/x-ndjson",
        )
        del val_records

        shard_entries: List[Tuple[str, int]] = []
        for idx in range(len(shard_records_list)):
            shard_recs = shard_records_list[idx]
            rec_count = len(shard_recs)
            shard_url = storage.upload_bytes(
                _jsonl_bytes(shard_recs),
                f"{job_id}/shards/chunk_{idx}.jsonl",
                content_type="application/x-ndjson",
            )
            shard_entries.append((shard_url, rec_count))
            shard_records_list[idx] = []

        gc.collect()
        return preprocessor, val_url, shard_entries

    @staticmethod
    def _prepare_image_zip(
        job_id: str,
        file_path: str,
        split_count: int,
        rules: Dict[str, Any],
        preset: str,
    ) -> Tuple[Dict[str, Any], str, List[Tuple[str, int]]]:
        raw_items: List[Tuple[List[str], bytes]] = []

        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            for info in infos:
                if not TrainingSplitter._is_safe_zip_member(info.filename):
                    raise ValueError(f"Unsafe ZIP path detected: {info.filename}")

            for info in infos:
                if info.is_dir():
                    continue
                norm_path = info.filename.replace("\\", "/")
                while norm_path.startswith("./"):
                    norm_path = norm_path[2:]
                if not norm_path.lower().endswith(IMAGE_EXTENSIONS):
                    continue
                parts = [p for p in norm_path.split("/") if p]
                if not parts:
                    continue
                raw_items.append((parts, zf.read(info)))

        if not raw_items:
            raise ValueError("Uploaded ZIP archive contains zero supported image files.")

        # Strip a single common wrapper directory (e.g. dataset/cats/1.png -> cats/1.png).
        if all(len(parts) >= 3 for parts, _ in raw_items):
            first_dirs = {parts[0] for parts, _ in raw_items}
            if len(first_dirs) == 1:
                raw_items = [(parts[1:], data) for parts, data in raw_items]

        labeled_items: List[Tuple[str, bytes]] = []
        labels: List[str] = []
        for parts, data in raw_items:
            label = parts[-2] if len(parts) >= 2 else "default"
            rel_path = "/".join(parts) if len(parts) >= 2 else f"{label}/{parts[0]}"
            labeled_items.append((rel_path, data))
            labels.append(label)
        del raw_items

        classes = sorted(set(labels))
        class_to_idx = {cls: i for i, cls in enumerate(classes)}
        idx_to_class = {str(i): cls for i, cls in enumerate(classes)}

        preprocessor: Dict[str, Any] = {
            "preset": preset,
            "format": "zip",
            "image_size": 64,
            "channels": 3,
            "norm_mean": [0.485, 0.456, 0.406],
            "norm_std": [0.229, 0.224, 0.225],
            "class_to_idx": class_to_idx,
            "idx_to_class": idx_to_class,
            "num_classes": len(classes),
        }

        val_items, shard_items_list = _stratified_split_and_shard(
            labeled_items,
            labels,
            float(rules["val_split_ratio"]),
            split_count,
        )
        del labeled_items, labels

        def _zip_bytes(entries: List[Tuple[str, bytes]]) -> bytes:
            buf = io.BytesIO()
            seen_names: set = set()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as out_zf:
                for idx, (rel_path, img_bytes) in enumerate(entries):
                    target_name = rel_path
                    if target_name in seen_names:
                        parent = posixpath.dirname(rel_path)
                        base = posixpath.basename(rel_path)
                        target_name = f"{parent}/{idx}_{base}" if parent else f"{idx}_{base}"
                    seen_names.add(target_name)
                    out_zf.writestr(target_name, img_bytes)
            return buf.getvalue()

        val_url = storage.upload_bytes(
            _zip_bytes(val_items),
            f"{job_id}/dataset/val_split.zip",
            content_type="application/zip",
        )
        del val_items

        shard_entries: List[Tuple[str, int]] = []
        for idx in range(len(shard_items_list)):
            shard_entries_items = shard_items_list[idx]
            item_count = len(shard_entries_items)
            zip_payload = _zip_bytes(shard_entries_items)
            shard_entries_items.clear()
            shard_items_list[idx] = []
            shard_url = storage.upload_bytes(
                zip_payload,
                f"{job_id}/shards/chunk_{idx}.zip",
                content_type="application/zip",
            )
            del zip_payload
            shard_entries.append((shard_url, item_count))

        gc.collect()
        return preprocessor, val_url, shard_entries

    @staticmethod
    def partition_training_data(
        job_id: str,
        file_path: str,
        split_count: int = 4,
        rules: Optional[Dict[str, Any]] = None,
        compute_mode: str = "gpu_only",
        custom_model_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fit global preprocessor.json, create stratified val_split, and stage K training shards."""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Training dataset not found at: {file_path}")

        raw_rules = dict(rules or {})
        merged_rules = {**DEFAULT_TRAINING_RULES, **raw_rules}
        training_mode = str(merged_rules.get("training_mode") or "preset").strip().lower()
        if training_mode not in ("preset", "custom"):
            training_mode = "custom" if custom_model_url else "preset"

        ext = os.path.splitext(file_path)[1].lower()
        effective_preset = TrainingSplitter._resolve_preset(
            ext,
            training_mode,
            raw_rules.get("preset"),
        )

        rounds = max(1, min(50, int(merged_rules.get("rounds", 5))))
        local_epochs = max(1, min(20, int(merged_rules.get("local_epochs", 2))))
        batch_size = max(4, min(256, int(merged_rules.get("batch_size", 32))))
        learning_rate = float(merged_rules.get("learning_rate", 0.001))
        val_split_ratio = max(0.05, min(0.4, float(merged_rules.get("val_split_ratio", 0.15))))

        merged_rules.update(
            {
                "training_mode": training_mode,
                "preset": effective_preset,
                "rounds": rounds,
                "local_epochs": local_epochs,
                "batch_size": batch_size,
                "learning_rate": learning_rate,
                "val_split_ratio": val_split_ratio,
            }
        )

        logger.info(
            "[TrainingSplitter] Preparing %s dataset (%s, mode=%s) for job %s",
            ext,
            effective_preset,
            training_mode,
            job_id,
        )

        if ext == ".csv":
            preprocessor, val_split_url, shard_entries = TrainingSplitter._prepare_csv(
                job_id,
                file_path,
                split_count,
                merged_rules,
                effective_preset or "tabular_classifier",
            )
        elif ext in TEXT_EXTENSIONS:
            preprocessor, val_split_url, shard_entries = TrainingSplitter._prepare_text(
                job_id,
                file_path,
                split_count,
                merged_rules,
                effective_preset or "text_classifier",
            )
        elif ext == ".zip":
            preprocessor, val_split_url, shard_entries = TrainingSplitter._prepare_image_zip(
                job_id,
                file_path,
                split_count,
                merged_rules,
                effective_preset or "image_classifier",
            )
        else:
            raise ValueError(
                f"Unsupported training dataset format '{ext}'. Expected .csv, .jsonl, .ndjson, .txt, or .zip."
            )

        preprocessor["training_mode"] = training_mode
        preprocessor_url = storage.upload_bytes(
            json.dumps(preprocessor, indent=2, ensure_ascii=False).encode("utf-8"),
            f"{job_id}/dataset/preprocessor.json",
            content_type="application/json",
        )

        shards_per_round = len(shard_entries)
        total_chunks = rounds * shards_per_round
        tasks: List[Dict[str, Any]] = []
        shard_manifest_template: List[Dict[str, Any]] = []

        for chunk_idx, (shard_url, sample_count) in enumerate(shard_entries):
            shard_manifest_template.append(
                {
                    "chunk_index": chunk_idx,
                    "raw_data_url": shard_url,
                    "sample_count": sample_count,
                }
            )
            tasks.append(
                attach_presigned_urls(
                    {
                        "job_id": job_id,
                        "task_id": f"{job_id}-r1-task-{uuid.uuid4().hex[:6]}",
                        "job_type": "model_training",
                        "raw_data_url": shard_url,
                        "chunk_index": chunk_idx,
                        "total_chunks": total_chunks,
                        "shards_per_round": shards_per_round,
                        "round": 1,
                        "total_rounds": rounds,
                        "compute_mode": compute_mode,
                        "retry_count": 0,
                        "rules": merged_rules,
                        "training_mode": training_mode,
                        "preset": effective_preset,
                        "preprocessor_url": preprocessor_url,
                        "custom_model_url": custom_model_url,
                        "global_weights_url": None,
                        "sample_count": sample_count,
                    },
                    storage,
                )
            )

        logger.info(
            "[TrainingSplitter] Staged %d shards/round x %d rounds (total_chunks=%d) for job %s",
            shards_per_round,
            rounds,
            total_chunks,
            job_id,
        )

        return {
            "tasks": tasks,
            "preprocessor_url": preprocessor_url,
            "val_split_url": val_split_url,
            "total_rounds": rounds,
            "shards_per_round": shards_per_round,
            "total_chunks": total_chunks,
            "preprocessor": preprocessor,
            "shard_manifest_template": shard_manifest_template,
            "training_mode": training_mode,
            "preset": effective_preset,
        }
