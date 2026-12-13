import ast
import builtins
import os
from typing import Any, Callable, Dict, Tuple


class ASTSecurityError(ValueError):
    """Raised when a custom model.py script violates the AST or runtime sandbox."""


ALLOWED_MODULES = frozenset(
    {
        "torch",
        "torchvision",
        "numpy",
        "math",
        "json",
        "csv",
        "random",
        "typing",
        "collections",
        "functools",
        "itertools",
        "PIL",
        "statistics",
        "re",
        "dataclasses",
    }
)

BLOCKED_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "input",
        "memoryview",
    }
)

ALLOWED_READ_MODES = frozenset({"r", "rt", "rb", "rU"})


def _is_dunder(name: str) -> bool:
    return bool(name) and (name.startswith("__") or name.endswith("__"))


def validate_custom_model_ast(source_code: str) -> ast.Module:
    """Validate custom model.py source against the DaeMon AST security policy.

    Allows whitelisted ML imports and nn.Module.__init__, rejects unsafe imports,
    relative imports, blocked builtins, and non-__init__ dunder escapes, and
    requires top-level build_model and train_shard definitions.
    """
    if not isinstance(source_code, str) or not source_code.strip():
        raise ASTSecurityError("Custom model.py source cannot be empty.")

    try:
        tree = ast.parse(source_code, filename="model.py", mode="exec")
    except SyntaxError as exc:
        line = exc.lineno or 1
        raise ASTSecurityError(f"Line {line}: SyntaxError in model.py: {exc.msg}") from exc

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 1)

        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_MODULES:
                    raise ASTSecurityError(
                        f"Line {lineno}: Import of module '{alias.name}' is not permitted."
                    )

        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                raise ASTSecurityError(
                    f"Line {lineno}: Relative imports are not permitted in custom model.py."
                )
            if not node.module:
                raise ASTSecurityError(
                    f"Line {lineno}: Empty import source is not permitted."
                )
            root = node.module.split(".")[0]
            if root not in ALLOWED_MODULES:
                raise ASTSecurityError(
                    f"Line {lineno}: Import from module '{node.module}' is not permitted."
                )
            for alias in node.names:
                if alias.name == "*":
                    raise ASTSecurityError(
                        f"Line {lineno}: Wildcard imports ('*') are not permitted."
                    )
                if _is_dunder(alias.name):
                    raise ASTSecurityError(
                        f"Line {lineno}: Importing dunder symbol '{alias.name}' is not permitted."
                    )

        elif isinstance(node, ast.Attribute):
            if _is_dunder(node.attr) and node.attr != "__init__":
                raise ASTSecurityError(
                    f"Line {lineno}: Access to dunder attribute '{node.attr}' is not permitted."
                )

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_dunder(node.name) and node.name != "__init__":
                raise ASTSecurityError(
                    f"Line {lineno}: Defining dunder function '{node.name}' is not permitted."
                )

        elif isinstance(node, ast.ClassDef):
            if _is_dunder(node.name):
                raise ASTSecurityError(
                    f"Line {lineno}: Defining dunder class '{node.name}' is not permitted."
                )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                raise ASTSecurityError(
                    f"Line {lineno}: Call to blocked builtin '{node.func.id}' is not permitted."
                )

        elif isinstance(node, ast.Name):
            if node.id in BLOCKED_CALLS:
                raise ASTSecurityError(
                    f"Line {lineno}: Reference to blocked builtin '{node.id}' is not permitted."
                )
            if _is_dunder(node.id):
                raise ASTSecurityError(
                    f"Line {lineno}: Reference to dunder name '{node.id}' is not permitted."
                )

        elif isinstance(node, ast.arg):
            if _is_dunder(node.arg):
                raise ASTSecurityError(
                    f"Line {lineno}: Dunder parameter name '{node.arg}' is not permitted."
                )

    top_level_funcs = {
        stmt.name
        for stmt in tree.body
        if isinstance(stmt, ast.FunctionDef)
    }
    missing = [fn for fn in ("build_model", "train_shard") if fn not in top_level_funcs]
    if missing:
        raise ASTSecurityError(
            "Custom model.py must define top-level functions: "
            + ", ".join(missing)
        )

    return tree


def _safe_import(
    name: str,
    globals: Dict[str, Any] = None,
    locals: Dict[str, Any] = None,
    fromlist: Tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    """Runtime import hook restricting imports to ALLOWED_MODULES with zero relative level."""
    if level != 0:
        raise ASTSecurityError("Relative imports are not permitted in custom model.py.")
    if not isinstance(name, str) or not name:
        raise ASTSecurityError("Invalid module import name.")
    root = name.split(".")[0]
    if root not in ALLOWED_MODULES:
        raise ASTSecurityError(f"Runtime import of '{name}' is not permitted.")
    return builtins.__import__(name, globals, locals, fromlist, level)


def _make_scoped_open(shard_root_dir: str) -> Callable[..., Any]:
    """Return a read-only open() restricted strictly to files under shard_root_dir."""
    real_root = os.path.realpath(shard_root_dir)

    def scoped_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, int) or not isinstance(file, str):
            raise PermissionError("Only string file paths within the shard directory may be opened.")
        if mode not in ALLOWED_READ_MODES:
            raise PermissionError(
                f"File mode '{mode}' is not permitted; only read-only modes {sorted(ALLOWED_READ_MODES)} are allowed."
            )
        if "opener" in kwargs and kwargs["opener"] is not None:
            raise PermissionError("Custom file openers are not permitted.")

        candidate = file if os.path.isabs(file) else os.path.join(real_root, file)
        real_target = os.path.realpath(candidate)
        try:
            common = os.path.commonpath([real_root, real_target])
        except ValueError as exc:
            raise PermissionError(
                f"Access denied outside shard directory for path: {file}"
            ) from exc

        if common != real_root:
            raise PermissionError(
                f"Access denied outside shard directory for path: {file}"
            )

        return builtins.open(real_target, mode, *args, **kwargs)

    return scoped_open


def build_restricted_globals(shard_root_dir: str) -> Dict[str, Any]:
    """Build restricted execution globals with safe builtins and shard-scoped open()."""
    safe_builtins: Dict[str, Any] = {
        "abs": abs,
        "all": all,
        "any": any,
        "bool": bool,
        "bytes": bytes,
        "callable": callable,
        "chr": chr,
        "dict": dict,
        "divmod": divmod,
        "enumerate": enumerate,
        "filter": filter,
        "float": float,
        "format": format,
        "frozenset": frozenset,
        "int": int,
        "isinstance": isinstance,
        "issubclass": issubclass,
        "iter": iter,
        "len": len,
        "list": list,
        "map": map,
        "max": max,
        "min": min,
        "next": next,
        "object": object,
        "ord": ord,
        "pow": pow,
        "print": print,
        "range": range,
        "repr": repr,
        "reversed": reversed,
        "round": round,
        "set": set,
        "slice": slice,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "super": super,
        "tuple": tuple,
        "type": type,
        "zip": zip,
        "__build_class__": builtins.__build_class__,
        "__import__": _safe_import,
        "open": _make_scoped_open(shard_root_dir),
        "Exception": Exception,
        "ValueError": ValueError,
        "TypeError": TypeError,
        "KeyError": KeyError,
        "IndexError": IndexError,
        "StopIteration": StopIteration,
        "RuntimeError": RuntimeError,
        "ZeroDivisionError": ZeroDivisionError,
        "AssertionError": AssertionError,
        "LookupError": LookupError,
        "ArithmeticError": ArithmeticError,
        "AttributeError": AttributeError,
        "PermissionError": PermissionError,
        "FileNotFoundError": FileNotFoundError,
        "OSError": OSError,
        "NotImplementedError": NotImplementedError,
    }
    return {
        "__builtins__": safe_builtins,
        "__name__": "custom_model",
    }
