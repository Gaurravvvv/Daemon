import csv
import io
import json
import math
import os
import posixpath
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
import torch
import torch.nn as nn

PRESET_NAMES: Tuple[str, ...] = (
    "tabular_classifier",
    "tabular_regressor",
    "text_classifier",
    "image_classifier",
)

IMAGE_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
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


def tokenize_text(text: str, vocab: Dict[str, int], max_seq_len: int = 128) -> List[int]:
    """Tokenize text into fixed-length integer IDs using a global vocabulary."""
    seq_len = max(1, int(max_seq_len))
    tokens = TOKEN_REGEX.findall((text or "").lower())
    pad_id = int(vocab.get("<PAD>", 0))
    unk_id = int(vocab.get("<UNK>", 1))
    ids = [int(vocab.get(tok, unk_id)) for tok in tokens[:seq_len]]
    if len(ids) < seq_len:
        ids.extend([pad_id] * (seq_len - len(ids)))
    return ids


class TabularMLP(nn.Module):
    """Compact LayerNorm MLP for tabular classification and regression (4 GB VRAM safe)."""

    def __init__(self, input_dim: int, output_dim: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, 128),
            nn.LayerNorm(128),
            nn.ReLU(),
            nn.Dropout(0.2),
            nn.Linear(128, 64),
            nn.LayerNorm(64),
            nn.ReLU(),
            nn.Dropout(0.1),
            nn.Linear(64, output_dim),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class TextClassifierNN(nn.Module):
    """Lightweight Embedding + Conv1d + AdaptiveMaxPool1d text classifier."""

    def __init__(self, vocab_size: int, num_classes: int, embed_dim: int = 64) -> None:
        super().__init__()
        self.embedding = nn.Embedding(vocab_size, embed_dim, padding_idx=0)
        self.conv = nn.Conv1d(embed_dim, 64, kernel_size=3, padding=1)
        self.relu = nn.ReLU()
        self.pool = nn.AdaptiveMaxPool1d(1)
        self.dropout = nn.Dropout(0.2)
        self.fc = nn.Linear(64, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        emb = self.embedding(x)
        emb = emb.permute(0, 2, 1)
        feat = self.relu(self.conv(emb))
        pooled = self.pool(feat).squeeze(-1)
        return self.fc(self.dropout(pooled))


class ImageCNN(nn.Module):
    """Compact 3-block GroupNorm + AdaptiveAvgPool2d CNN compatible with FedAvg and batch_size=1."""

    def __init__(self, num_classes: int) -> None:
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(3, 32, kernel_size=3, padding=1),
            nn.GroupNorm(8, 32),
            nn.ReLU(),
            nn.MaxPool2d(2),
            nn.Conv2d(32, 64, kernel_size=3, padding=1),
            nn.GroupNorm(8, 64),
            nn.ReLU(),
            nn.MaxPool2d(2),
            nn.Conv2d(64, 128, kernel_size=3, padding=1),
            nn.GroupNorm(8, 128),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d((1, 1)),
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(0.25),
            nn.Linear(128, num_classes),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.classifier(self.features(x))


def build_preset_model(preset: str, preprocessor: Dict[str, Any]) -> nn.Module:
    """Instantiate the matching PyTorch preset model from global preprocessor dimensions."""
    clean_preset = (preset or "").strip().lower()
    if clean_preset == "tabular_classifier":
        input_dim = max(1, int(preprocessor.get("input_dim", 1)))
        num_classes = max(1, int(preprocessor.get("num_classes", 2)))
        return TabularMLP(input_dim=input_dim, output_dim=num_classes)
    if clean_preset == "tabular_regressor":
        input_dim = max(1, int(preprocessor.get("input_dim", 1)))
        output_dim = max(1, int(preprocessor.get("output_dim", 1)))
        return TabularMLP(input_dim=input_dim, output_dim=output_dim)
    if clean_preset == "text_classifier":
        vocab_size = max(2, int(preprocessor.get("vocab_size", len(preprocessor.get("vocab", {})) or 2)))
        num_classes = max(1, int(preprocessor.get("num_classes", 2)))
        embed_dim = int(preprocessor.get("embed_dim", 64))
        return TextClassifierNN(vocab_size=vocab_size, num_classes=num_classes, embed_dim=embed_dim)
    if clean_preset == "image_classifier":
        num_classes = max(1, int(preprocessor.get("num_classes", 2)))
        return ImageCNN(num_classes=num_classes)
    raise ValueError(f"Unsupported NN preset: '{preset}'")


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


def _load_tabular_tensors(
    preset: str,
    shard_path: str,
    preprocessor: Dict[str, Any],
) -> Tuple[torch.Tensor, torch.Tensor]:
    numeric_columns: List[str] = list(preprocessor.get("numeric_columns") or [])
    categorical_columns: List[str] = list(preprocessor.get("categorical_columns") or [])
    num_stats: Dict[str, Dict[str, float]] = preprocessor.get("num_stats") or {}
    cat_vocabs: Dict[str, Dict[str, int]] = preprocessor.get("cat_vocabs") or {}
    target_col: Optional[str] = preprocessor.get("target_column")
    class_to_idx: Dict[str, int] = preprocessor.get("class_to_idx") or {}
    target_mean = float(preprocessor.get("target_mean", 0.0))
    target_std = float(preprocessor.get("target_std", 1.0))
    if abs(target_std) < 1e-8:
        target_std = 1.0

    input_dim = int(
        preprocessor.get("input_dim")
        or (len(numeric_columns) + sum(len(cat_vocabs.get(c, {"<UNK>": 0})) for c in categorical_columns))
    )

    features: List[List[float]] = []
    targets_cls: List[int] = []
    targets_reg: List[float] = []

    with open(shard_path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"CSV shard has no header: {shard_path}")
        resolved_target = target_col if target_col in reader.fieldnames else reader.fieldnames[-1]

        for row in reader:
            raw_target = (row.get(resolved_target) or "").strip()
            if not raw_target:
                continue

            if preset == "tabular_regressor":
                parsed_y = _parse_float(raw_target)
                if parsed_y is None:
                    continue
                targets_reg.append((parsed_y - target_mean) / target_std)
            else:
                if raw_target not in class_to_idx:
                    continue
                targets_cls.append(int(class_to_idx[raw_target]))

            vec: List[float] = []
            for col in numeric_columns:
                stats = num_stats.get(col) or {}
                fill_val = float(stats.get("fill", 0.0))
                mean_val = float(stats.get("mean", 0.0))
                std_val = float(stats.get("std", 1.0))
                if abs(std_val) < 1e-8:
                    std_val = 1.0
                val = _parse_float(row.get(col))
                if val is None:
                    val = fill_val
                vec.append((val - mean_val) / std_val)

            for col in categorical_columns:
                vocab = cat_vocabs.get(col) or {"<UNK>": 0}
                width = max(1, len(vocab))
                one_hot = [0.0] * width
                raw_cat = (row.get(col) or "").strip()
                unk_idx = int(vocab.get("<UNK>", 0))
                idx = int(vocab.get(raw_cat, unk_idx))
                if 0 <= idx < width:
                    one_hot[idx] = 1.0
                vec.extend(one_hot)

            if len(vec) < input_dim:
                vec.extend([0.0] * (input_dim - len(vec)))
            elif len(vec) > input_dim:
                vec = vec[:input_dim]
            features.append(vec)

    if not features:
        raise ValueError(f"Zero valid tabular samples loaded from {shard_path}")

    x_tensor = torch.tensor(features, dtype=torch.float32)
    if preset == "tabular_regressor":
        y_tensor = torch.tensor(targets_reg, dtype=torch.float32).unsqueeze(1)
    else:
        y_tensor = torch.tensor(targets_cls, dtype=torch.long)
    return x_tensor, y_tensor


def _resolve_record_value(
    record: Dict[str, Any],
    preferred_key: Optional[str],
    candidates: Tuple[str, ...],
) -> Optional[str]:
    if preferred_key and preferred_key in record and record[preferred_key] is not None:
        return str(record[preferred_key])
    for key in candidates:
        if key in record and record[key] is not None:
            return str(record[key])
    return None


def _load_text_tensors(
    shard_path: str,
    preprocessor: Dict[str, Any],
) -> Tuple[torch.Tensor, torch.Tensor]:
    vocab: Dict[str, int] = preprocessor.get("vocab") or {"<PAD>": 0, "<UNK>": 1}
    max_seq_len = int(preprocessor.get("max_seq_len", 128))
    text_field = preprocessor.get("text_field")
    label_field = preprocessor.get("label_field")
    class_to_idx: Dict[str, int] = preprocessor.get("class_to_idx") or {}

    sequences: List[List[int]] = []
    labels: List[int] = []

    with open(shard_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue

            text_val = _resolve_record_value(record, text_field, TEXT_FIELD_CANDIDATES)
            label_val = _resolve_record_value(record, label_field, LABEL_FIELD_CANDIDATES)
            if text_val is None or label_val is None:
                continue
            clean_label = label_val.strip()
            if clean_label not in class_to_idx:
                continue

            sequences.append(tokenize_text(text_val, vocab, max_seq_len=max_seq_len))
            labels.append(int(class_to_idx[clean_label]))

    if not sequences:
        raise ValueError(f"Zero valid text samples loaded from {shard_path}")

    return (
        torch.tensor(sequences, dtype=torch.long),
        torch.tensor(labels, dtype=torch.long),
    )


def _preprocess_pil_image(
    img: Image.Image,
    image_size: int,
    norm_mean: np.ndarray,
    norm_std: np.ndarray,
) -> np.ndarray:
    resampling = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
    rgb = img.convert("RGB").resize((image_size, image_size), resampling)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    arr = (arr - norm_mean) / norm_std
    return np.transpose(arr, (2, 0, 1)).copy()


def _load_image_tensors(
    shard_path: str,
    preprocessor: Dict[str, Any],
) -> Tuple[torch.Tensor, torch.Tensor]:
    image_size = max(8, int(preprocessor.get("image_size", 64)))
    norm_mean = np.asarray(preprocessor.get("norm_mean", [0.485, 0.456, 0.406]), dtype=np.float32)
    norm_std = np.asarray(preprocessor.get("norm_std", [0.229, 0.224, 0.225]), dtype=np.float32)
    class_to_idx: Dict[str, int] = preprocessor.get("class_to_idx") or {}

    images: List[np.ndarray] = []
    labels: List[int] = []

    if os.path.isdir(shard_path):
        for root, _, files in sorted(os.walk(shard_path)):
            label_name = os.path.basename(root)
            if label_name not in class_to_idx:
                continue
            for fname in sorted(files):
                if not fname.lower().endswith(IMAGE_EXTENSIONS):
                    continue
                full_path = os.path.join(root, fname)
                with Image.open(full_path) as im:
                    images.append(_preprocess_pil_image(im, image_size, norm_mean, norm_std))
                labels.append(int(class_to_idx[label_name]))
    else:
        with zipfile.ZipFile(shard_path, "r") as zf:
            infos = zf.infolist()
            for info in infos:
                if not _is_safe_zip_member(info.filename):
                    raise ValueError(f"Unsafe ZIP path detected: {info.filename}")
            for info in infos:
                if info.is_dir():
                    continue
                norm_name = info.filename.replace("\\", "/")
                if not norm_name.lower().endswith(IMAGE_EXTENSIONS):
                    continue
                parent = posixpath.basename(posixpath.dirname(norm_name)) or "default"
                if parent not in class_to_idx:
                    continue
                raw_bytes = zf.read(info)
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    images.append(_preprocess_pil_image(im, image_size, norm_mean, norm_std))
                labels.append(int(class_to_idx[parent]))

    if not images:
        raise ValueError(f"Zero valid image samples loaded from {shard_path}")

    stacked = np.stack(images, axis=0)
    return (
        torch.from_numpy(stacked).to(dtype=torch.float32),
        torch.tensor(labels, dtype=torch.long),
    )


def load_preset_tensors(
    preset: str,
    shard_path: str,
    preprocessor: Dict[str, Any],
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Load a shard or validation split into aligned PyTorch feature and target tensors."""
    clean_preset = (preset or "").strip().lower()
    if clean_preset in ("tabular_classifier", "tabular_regressor"):
        return _load_tabular_tensors(clean_preset, shard_path, preprocessor)
    if clean_preset == "text_classifier":
        return _load_text_tensors(shard_path, preprocessor)
    if clean_preset == "image_classifier":
        return _load_image_tensors(shard_path, preprocessor)
    raise ValueError(f"Unsupported NN preset: '{preset}'")


def evaluate_preset_model(
    model: nn.Module,
    preset: str,
    val_path: str,
    preprocessor: Dict[str, Any],
    batch_size: int = 64,
    device: str = "cpu",
) -> Dict[str, Any]:
    """Evaluate a preset PyTorch model on a held-out validation split."""
    clean_preset = (preset or "").strip().lower()
    x_val, y_val = load_preset_tensors(clean_preset, val_path, preprocessor)
    n_samples = int(x_val.shape[0])
    target_device = torch.device(device)
    model.to(target_device)
    model.eval()

    is_regression = clean_preset == "tabular_regressor"
    criterion: nn.Module = nn.MSELoss(reduction="sum") if is_regression else nn.CrossEntropyLoss(reduction="sum")

    total_loss = 0.0
    correct = 0
    step = max(1, int(batch_size))

    with torch.no_grad():
        for start in range(0, n_samples, step):
            xb = x_val[start : start + step].to(target_device)
            yb = y_val[start : start + step].to(target_device)
            logits = model(xb)
            loss_val = criterion(logits, yb)
            total_loss += float(loss_val.item())
            if not is_regression:
                preds = logits.argmax(dim=1)
                correct += int((preds == yb).sum().item())

    val_loss = total_loss / max(1, n_samples)
    if is_regression:
        return {
            "val_loss": round(val_loss, 6),
            "val_accuracy": None,
            "val_rmse": round(math.sqrt(max(0.0, val_loss)), 6),
            "val_samples": n_samples,
        }

    return {
        "val_loss": round(val_loss, 6),
        "val_accuracy": round(correct / max(1, n_samples), 6),
        "val_rmse": None,
        "val_samples": n_samples,
    }
