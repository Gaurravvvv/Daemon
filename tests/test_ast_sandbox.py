import os
import shutil
import sys
import tempfile

import pytest

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "orchestrator"))
sys.path.insert(0, os.path.join(BASE_DIR, "worker"))

from core.ast_sandbox import (  # noqa: E402
    ASTSecurityError,
    build_restricted_globals,
    validate_custom_model_ast,
)
from core.training_splitter import STARTER_MODEL_PY  # noqa: E402


def test_orchestrator_and_worker_ast_sandbox_byte_identical():
    orch_path = os.path.join(BASE_DIR, "orchestrator", "core", "ast_sandbox.py")
    work_path = os.path.join(BASE_DIR, "worker", "strategies", "ast_sandbox.py")
    with open(orch_path, "rb") as f1, open(work_path, "rb") as f2:
        assert f1.read() == f2.read()


def test_valid_nn_module_with_init_passes():
    torch = pytest.importorskip("torch")
    source = """
import csv
import torch
import torch.nn as nn

class Net(nn.Module):
    def __init__(self, in_dim: int, num_classes: int):
        super().__init__()
        self.fc = nn.Linear(in_dim, num_classes)

    def forward(self, x):
        return self.fc(x)

def build_model(config: dict):
    return Net(int(config.get("input_dim", 2)), int(config.get("num_classes", 2)))

def train_shard(model, shard_path: str, config: dict, device):
    rows = []
    with open(shard_path, "r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows.append(row)
    x = torch.randn(len(rows), int(config.get("input_dim", 2)), device=device)
    out = model(x)
    return {"sample_count": len(rows), "loss": float(out.abs().mean().item()), "accuracy": 1.0}
"""
    tree = validate_custom_model_ast(source)

    tmp_dir = tempfile.mkdtemp(prefix="daemon_ast_ok_")
    try:
        shard_csv = os.path.join(tmp_dir, "chunk_0.csv")
        with open(shard_csv, "w", encoding="utf-8") as fh:
            fh.write("f1,f2,label\n1.0,2.0,a\n3.0,4.0,b\n")

        safe_globals = build_restricted_globals(tmp_dir)
        exec(compile(tree, "model.py", "exec"), safe_globals)
        model = safe_globals["build_model"]({"input_dim": 2, "num_classes": 2})
        assert isinstance(model, torch.nn.Module)
        metrics = safe_globals["train_shard"](
            model,
            shard_csv,
            {"input_dim": 2, "num_classes": 2},
            torch.device("cpu"),
        )
        assert metrics["sample_count"] == 2
        assert isinstance(metrics["loss"], float)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_starter_model_py_passes_ast_and_executes():
    torch = pytest.importorskip("torch")
    tree = validate_custom_model_ast(STARTER_MODEL_PY)

    tmp_dir = tempfile.mkdtemp(prefix="daemon_starter_ok_")
    try:
        shard_csv = os.path.join(tmp_dir, "chunk_0.csv")
        with open(shard_csv, "w", encoding="utf-8") as fh:
            fh.write("f1,f2,label\n0.1,0.2,a\n0.9,0.8,b\n0.2,0.1,a\n0.8,0.9,b\n")

        config = {
            "input_dim": 2,
            "num_classes": 2,
            "numeric_columns": ["f1", "f2"],
            "categorical_columns": [],
            "num_stats": {
                "f1": {"mean": 0.5, "std": 0.4, "fill": 0.5},
                "f2": {"mean": 0.5, "std": 0.4, "fill": 0.5},
            },
            "cat_vocabs": {},
            "class_to_idx": {"a": 0, "b": 1},
            "target_column": "label",
            "local_epochs": 1,
            "batch_size": 2,
            "learning_rate": 0.01,
        }
        safe_globals = build_restricted_globals(tmp_dir)
        exec(compile(tree, "model.py", "exec"), safe_globals)
        model = safe_globals["build_model"](config)
        assert isinstance(model, torch.nn.Module)
        result = safe_globals["train_shard"](model, shard_csv, config, torch.device("cpu"))
        assert result["sample_count"] == 4
        assert result["loss"] >= 0.0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.mark.parametrize(
    "import_stmt",
    [
        "import os",
        "import sys",
        "import subprocess",
        "import pathlib",
        "import socket",
        "import importlib",
        "import shutil",
        "import ctypes",
        "import pickle",
        "from os import path",
        "from . import helper",
    ],
)
def test_blocked_imports_rejected(import_stmt):
    source = f"""
{import_stmt}
def build_model(config):
    return None
def train_shard(model, shard_path, config, device):
    return {{"sample_count": 1, "loss": 0.0}}
"""
    with pytest.raises(ASTSecurityError, match=r"Line \d+:"):
        validate_custom_model_ast(source)


@pytest.mark.parametrize(
    "bad_expr",
    [
        'eval("1")',
        'exec("pass")',
        'getattr(model, "__class__")',
        "model.__subclasses__()",
        "train_shard.__globals__",
        "__builtins__",
    ],
)
def test_blocked_calls_and_dunder_escapes_rejected(bad_expr):
    source = f"""
def build_model(config):
    return None
def train_shard(model, shard_path, config, device):
    _ = {bad_expr}
    return {{"sample_count": 1, "loss": 0.0}}
"""
    with pytest.raises(ASTSecurityError, match=r"Line \d+:"):
        validate_custom_model_ast(source)


def test_missing_contract_functions_rejected():
    only_build = """
import torch.nn as nn
def build_model(config):
    return nn.Linear(4, 2)
"""
    with pytest.raises(ASTSecurityError, match="train_shard"):
        validate_custom_model_ast(only_build)

    only_train = """
def train_shard(model, shard_path, config, device):
    return {"sample_count": 1, "loss": 0.1}
"""
    with pytest.raises(ASTSecurityError, match="build_model"):
        validate_custom_model_ast(only_train)


def test_scoped_open_allows_shard_read_and_blocks_write_or_escape():
    parent_dir = tempfile.mkdtemp(prefix="daemon_scoped_open_")
    try:
        shard_dir = os.path.join(parent_dir, "shard")
        os.makedirs(shard_dir, exist_ok=True)
        inside_file = os.path.join(shard_dir, "data.csv")
        outside_file = os.path.join(parent_dir, "secret.txt")

        with open(inside_file, "w", encoding="utf-8") as fh:
            fh.write("col1,label\n1,yes\n")
        with open(outside_file, "w", encoding="utf-8") as fh:
            fh.write("SECRET_TOKEN")

        safe_globals = build_restricted_globals(shard_dir)
        scoped_open = safe_globals["__builtins__"]["open"]

        with scoped_open(inside_file, "r", encoding="utf-8") as fh:
            assert "SECRET_TOKEN" not in fh.read()

        with scoped_open("data.csv", "rb") as fh:
            assert b"col1,label" in fh.read()

        with pytest.raises(PermissionError):
            scoped_open(inside_file, "w")

        with pytest.raises(PermissionError):
            scoped_open(os.path.join(shard_dir, "..", "secret.txt"), "r")

        with pytest.raises(PermissionError):
            scoped_open(outside_file, "r")

        with pytest.raises(PermissionError):
            scoped_open(0, "r")
    finally:
        shutil.rmtree(parent_dir, ignore_errors=True)
