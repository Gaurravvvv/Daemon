import ast
import builtins
import os
import types
from typing import Any, Callable, Dict, Optional, Set, Tuple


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

BLOCKED_ATTR_NAMES = frozenset({"format", "format_map"})

BLOCKED_SUBMODULES = frozenset(
    {
        "torch.hub",
        "torch.utils.cpp_extension",
        "torch.serialization",
        "torch.package",
    }
)

BLOCKED_QUALIFIED_SYMBOLS = frozenset(
    {
        "torch.load",
        "torch.jit.load",
        "torch.serialization.load",
        "torch.hub.load",
        "torch.hub.load_state_dict_from_url",
        "torch.hub.download_url_to_file",
        "torch.utils.cpp_extension.load",
        "torch.utils.cpp_extension.load_inline",
    }
)

BLOCKED_IMPORT_SYMBOLS: Dict[str, frozenset] = {
    "torch": frozenset({"hub", "load", "serialization", "package"}),
    "torch.jit": frozenset({"load"}),
    "torch.utils": frozenset({"cpp_extension"}),
    "PIL.Image": frozenset({"open"}),
}


def _is_dunder(name: str) -> bool:
    return bool(name) and (name.startswith("__") or name.endswith("__"))


def _is_blocked_submodule(module_name: str) -> bool:
    return module_name in BLOCKED_SUBMODULES or any(
        module_name.startswith(f"{sub}.") for sub in BLOCKED_SUBMODULES
    )


def _resolve_dotted_name(node: ast.AST, alias_map: Dict[str, str]) -> str:
    parts = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return ""
    parts.append(alias_map.get(cur.id, cur.id))
    return ".".join(reversed(parts))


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

    alias_map: Dict[str, str] = {}
    open_bound_vars: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                alias_map[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                alias_map[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.With):
            for item in node.items:
                if (
                    isinstance(item.context_expr, ast.Call)
                    and isinstance(item.context_expr.func, ast.Name)
                    and item.context_expr.func.id == "open"
                    and isinstance(item.optional_vars, ast.Name)
                ):
                    open_bound_vars.add(item.optional_vars.id)
        elif isinstance(node, ast.Assign):
            if (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "open"
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        open_bound_vars.add(target.id)

    allowed_image_open_nodes: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            resolved = _resolve_dotted_name(node.func, alias_map)
            if resolved in ("PIL.Image.open", "Image.open"):
                if (
                    len(node.args) == 1
                    and not node.keywords
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in open_bound_vars
                ):
                    allowed_image_open_nodes.add(id(node.func))

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 1)

        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_MODULES:
                    raise ASTSecurityError(
                        f"Line {lineno}: Import of module '{alias.name}' is not permitted."
                    )
                if _is_blocked_submodule(alias.name):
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
            if _is_blocked_submodule(node.module):
                raise ASTSecurityError(
                    f"Line {lineno}: Import from module '{node.module}' is not permitted."
                )
            blocked_syms = BLOCKED_IMPORT_SYMBOLS.get(node.module, frozenset())
            for alias in node.names:
                if alias.name == "*":
                    raise ASTSecurityError(
                        f"Line {lineno}: Wildcard imports ('*') are not permitted."
                    )
                if _is_dunder(alias.name):
                    raise ASTSecurityError(
                        f"Line {lineno}: Importing dunder symbol '{alias.name}' is not permitted."
                    )
                if alias.name in blocked_syms:
                    raise ASTSecurityError(
                        f"Line {lineno}: Importing '{node.module}.{alias.name}' is not permitted."
                    )

        elif isinstance(node, ast.Attribute):
            if _is_dunder(node.attr) and node.attr != "__init__":
                raise ASTSecurityError(
                    f"Line {lineno}: Access to dunder attribute '{node.attr}' is not permitted."
                )
            if node.attr in BLOCKED_ATTR_NAMES:
                raise ASTSecurityError(
                    f"Line {lineno}: Access to '{node.attr}' is not permitted in custom model.py."
                )
            resolved = _resolve_dotted_name(node, alias_map)
            if resolved:
                if _is_blocked_submodule(resolved) or resolved in BLOCKED_QUALIFIED_SYMBOLS:
                    raise ASTSecurityError(
                        f"Line {lineno}: Access to '{resolved}' is not permitted in custom model.py."
                    )
                if resolved in ("PIL.Image.open", "Image.open") and id(node) not in allowed_image_open_nodes:
                    raise ASTSecurityError(
                        f"Line {lineno}: Direct Image.open path access is not permitted; open files via scoped open() first."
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
            if isinstance(node.func, ast.Attribute):
                resolved = _resolve_dotted_name(node.func, alias_map)
                if resolved in ("PIL.Image.open", "Image.open") and id(node.func) not in allowed_image_open_nodes:
                    raise ASTSecurityError(
                        f"Line {lineno}: Direct Image.open path access is not permitted; open files via scoped open() first."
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


def _make_scoped_image_open(shard_root_dir: str, real_image_open: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap PIL.Image.open so file paths cannot escape shard_root_dir."""
    real_root = os.path.realpath(shard_root_dir)

    def scoped_image_open(fp: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if hasattr(fp, "read") and not isinstance(fp, (str, bytes, os.PathLike)):
            return real_image_open(fp, mode=mode, *args, **kwargs)
        if isinstance(fp, os.PathLike):
            fp = os.fspath(fp)
        if not isinstance(fp, str):
            raise PermissionError("Only shard-scoped paths or opened file handles are permitted in Image.open.")
        candidate = fp if os.path.isabs(fp) else os.path.join(real_root, fp)
        real_target = os.path.realpath(candidate)
        try:
            common = os.path.commonpath([real_root, real_target])
        except ValueError as exc:
            raise PermissionError(f"Access denied outside shard directory for image path: {fp}") from exc
        if common != real_root:
            raise PermissionError(f"Access denied outside shard directory for image path: {fp}")
        return real_image_open(real_target, mode=mode, *args, **kwargs)

    return scoped_image_open


def _wrap_pil_module(mod: Any, shard_root_dir: str) -> Any:
    """Return a sandboxed shallow proxy for PIL / PIL.Image with scoped Image.open."""
    mod_name = getattr(mod, "__name__", "")
    if mod_name == "PIL.Image" and hasattr(mod, "open"):
        proxy = types.ModuleType("PIL.Image")
        proxy.__dict__.update(mod.__dict__)
        proxy.open = _make_scoped_image_open(shard_root_dir, mod.open)
        return proxy
    if mod_name == "PIL":
        pil_proxy = types.ModuleType("PIL")
        pil_proxy.__dict__.update(mod.__dict__)
        real_img_mod = getattr(mod, "Image", None)
        if real_img_mod is not None and hasattr(real_img_mod, "open"):
            img_proxy = types.ModuleType("PIL.Image")
            img_proxy.__dict__.update(real_img_mod.__dict__)
            img_proxy.open = _make_scoped_image_open(shard_root_dir, real_img_mod.open)
            pil_proxy.Image = img_proxy
        return pil_proxy
    return mod


def _make_safe_import(shard_root_dir: Optional[str] = None) -> Callable[..., Any]:
    """Return a runtime import hook restricting imports to ALLOWED_MODULES and blocking unsafe submodules."""

    def safe_import(
        name: str,
        globals: Dict[str, Any] = None,
        locals: Dict[str, Any] = None,
        fromlist: Tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        if level != 0:
            raise ASTSecurityError("Relative imports are not permitted in custom model.py.")
        if not isinstance(name, str) or not name:
            raise ASTSecurityError("Invalid module import name.")
        root = name.split(".")[0]
        if root not in ALLOWED_MODULES or _is_blocked_submodule(name):
            raise ASTSecurityError(f"Runtime import of '{name}' is not permitted.")
        blocked_syms = BLOCKED_IMPORT_SYMBOLS.get(name, frozenset())
        for sym in fromlist or ():
            if sym in blocked_syms or _is_blocked_submodule(f"{name}.{sym}"):
                raise ASTSecurityError(f"Runtime import of '{name}.{sym}' is not permitted.")
        mod = builtins.__import__(name, globals, locals, fromlist, level)
        if shard_root_dir and name in ("PIL", "PIL.Image"):
            return _wrap_pil_module(mod, shard_root_dir)
        return mod

    return safe_import


_safe_import = _make_safe_import()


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
        "__import__": _make_safe_import(shard_root_dir),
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
