"""Keep the fake Binary Ninja API honest: compare it, and the plugin's calls, with the real Python API sources.

The real sources are only parsed (``ast``), never imported, so no Binary Ninja
core or license is needed.  The module is skipped when no installation is
found (as on CI); set ``BN_PYTHON_DIR`` to the ``python`` directory of an
installation (the one that contains ``binaryninja/``) to check a specific one.
"""

from __future__ import annotations

import ast
import functools
import inspect
import os
from pathlib import Path

import binaryninja as fake
import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "legacy_demangler"
SOURCES = (PACKAGE / "bn_adapter.py", PACKAGE / "plugin.py")


def _candidates():
    if os.environ.get("BN_PYTHON_DIR"):
        yield Path(os.environ["BN_PYTHON_DIR"])
    local = os.environ.get("LOCALAPPDATA")
    if local:
        yield Path(local) / "Programs" / "Vector35" / "BinaryNinja" / "python"
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(env):
            yield Path(os.environ[env]) / "Vector35" / "BinaryNinja" / "python"
    yield Path("/Applications/Binary Ninja.app/Contents/Resources/python")
    yield Path.home() / "binaryninja" / "python"
    yield Path("/opt/binaryninja/python")


API = next((p / "binaryninja" for p in _candidates() if (p / "binaryninja" / "binaryview.py").is_file()), None)
pytestmark = pytest.mark.skipif(API is None, reason="no Binary Ninja Python API sources found")

MODULE_FUNCTIONS = {
    "log.py": ["log_debug", "log_info", "log_warn", "log_error"],
    "interaction.py": ["show_message_box", "show_markdown_report", "get_text_line_input"],
    "mainthread.py": ["execute_on_main_thread"],
    "__init__.py": ["core_ui_enabled"],
}
CLASS_METHODS = {
    ("plugin.py", "PluginCommand"): ["register", "register_for_address"],
    ("settings.py", "Settings"): ["__init__", "register_group", "register_setting", "contains", "get_bool", "get_string",
                                  "set_bool", "set_string"],
    ("plugin.py", "BackgroundTask"): ["__init__", "finish", "cancel"],
    ("plugin.py", "BackgroundTaskThread"): ["__init__", "run", "start", "join"],
    ("binaryview.py", "BinaryView"): ["get_symbols", "get_symbol_at", "define_user_symbol", "define_auto_symbol",
                                      "undefine_user_symbol", "get_comment_at", "set_comment_at", "get_data_var_at",
                                      "define_data_var", "define_user_data_var", "undefine_user_data_var",
                                      "get_function_at", "get_code_refs_from", "get_data_refs_from", "store_metadata",
                                      "query_metadata", "remove_metadata", "undoable_transaction",
                                      "bulk_modify_symbols", "show_markdown_report"],
    ("types.py", "Symbol"): ["__init__"],
    ("types.py", "Type"): ["void", "bool", "char", "int", "float", "wide_char", "pointer", "array", "function",
                           "named_type_reference", "with_confidence", "mutable_copy"],
    ("types.py", "QualifiedName"): ["__init__"],
    ("types.py", "FunctionParameter"): ["__init__"],
    ("function.py", "Function"): ["set_user_type", "set_auto_type"],
    ("demangle.py", "Demangler"): ["register", "is_mangled_string", "demangle"],
    ("demangle.py", "DemanglerConfig"): ["__init__"],
    ("log.py", "Logger"): ["__init__", "log_debug", "log_info", "log_warn", "log_error"],
}
#: Fake classes whose names differ from the real ones.
FAKE_CLASSES = {"BinaryView": fake.FakeBinaryView, "Function": fake.FakeFunction, "Logger": fake.log.Logger}
CLASS_ATTRIBUTES = {
    ("types.py", "CoreSymbol"): ["type", "address", "raw_name", "short_name", "full_name", "auto", "binding",
                                 "namespace", "ordinal"],
    ("binaryview.py", "BinaryView"): ["file", "platform"],
    ("filemetadata.py", "FileMetadata"): ["session_id"],
    ("function.py", "Function"): ["type", "has_user_type"],
    ("binaryview.py", "CoreDataVariable"): ["type", "auto_discovered"],
    ("types.py", "Type"): ["width", "confidence"],
    ("plugin.py", "BackgroundTask"): ["progress", "cancelled"],
    ("platform.py", "Platform"): ["name", "arch", "cdecl_calling_convention", "stdcall_calling_convention",
                                  "fastcall_calling_convention", "calling_conventions"],
    ("architecture.py", "Architecture"): ["calling_conventions"],
}
ENUMS = ["SymbolType", "SymbolBinding", "MessageBoxButtonSet", "MessageBoxIcon", "MessageBoxButtonResult",
         "NamedTypeReferenceClass", "ReferenceType", "TypeClass", "SettingsScope", "LogLevel"]


@functools.lru_cache(maxsize=None)
def _tree(name):
    return ast.parse((API / name).read_text(encoding="utf-8"))


def _real_params(node):
    args = node.args
    names = [a.arg for a in args.posonlyargs + args.args]
    if names and names[0] in ("self", "cls"):
        names = names[1:]
    return names + [a.arg for a in args.kwonlyargs]


def _fake_params(func):
    params = list(inspect.signature(func).parameters.values())
    return [p.name for p in params if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]


def _class(tree, name):
    return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)


def _method(module, cls, name):
    return next(n for n in _class(_tree(module), cls).body if isinstance(n, ast.FunctionDef) and n.name == name)


def _sources():
    return [ast.parse(source.read_text(encoding="utf-8")) for source in SOURCES]


@pytest.mark.parametrize("module, name", [(m, n) for m, names in MODULE_FUNCTIONS.items() for n in names])
def test_module_functions(module, name):
    real = next(n for n in _tree(module).body if isinstance(n, ast.FunctionDef) and n.name == name)
    assert _fake_params(getattr(fake, name)) == _real_params(real)


@pytest.mark.parametrize("module, cls, name", [(m, c, n) for (m, c), names in CLASS_METHODS.items() for n in names])
def test_class_methods(module, cls, name):
    real = _method(module, cls, name)
    method = inspect.getattr_static(FAKE_CLASSES.get(cls) or getattr(fake, cls), name)
    if isinstance(method, (classmethod, staticmethod)):
        method = method.__func__
    params = _fake_params(method)
    if params and params[0] in ("self", "cls"):
        params = params[1:]
    real_params = [p for p in _real_params(real) if p != "handle"]
    assert params[: len(real_params)] == real_params


@pytest.mark.parametrize("module, cls, name",
                         [(m, c, n) for (m, c), names in CLASS_ATTRIBUTES.items() for n in names])
def test_attributes_used_by_the_plugin_exist(module, cls, name):
    real = _class(_tree(module), cls)
    defined = {n.name for n in real.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    annotated = {n.target.id for n in real.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
    assert name in defined | annotated, f"{cls}.{name} is not defined by the real API"


@pytest.mark.parametrize("name", ENUMS)
def test_enum_values(name):
    real = _class(_tree("enums.py"), name)
    values = {t.targets[0].id: ast.literal_eval(t.value) for t in real.body
              if isinstance(t, ast.Assign) and isinstance(t.targets[0], ast.Name)}
    assert {m.name: int(m.value) for m in getattr(fake, name)}.items() <= values.items()


def _star_exports(module):
    tree = _tree(f"{module}.py")
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "__all__" for t in node.targets):
            return set(ast.literal_eval(node.value))
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and not n.name.startswith("_")}


def _exported_names():
    # Submodules (``binaryninja.log``) are attributes of the package once imported.
    names = {path.stem for path in API.glob("*.py")}
    for node in _tree("__init__.py").body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 1 and node.module and \
                (API / f"{node.module}.py").is_file():
            if any(alias.name == "*" for alias in node.names):
                names |= _star_exports(node.module)
            else:
                names.update(alias.asname or alias.name for alias in node.names)
    return names


def test_every_binaryninja_name_the_plugin_uses_is_exported():
    used = set()
    for tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "bn":
                used.add(node.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("getattr", "hasattr") \
                    and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id == "bn" \
                    and isinstance(node.args[1], ast.Constant):
                used.add(node.args[1].value)
    assert used >= {"PluginCommand", "Settings", "BackgroundTaskThread", "Demangler", "Symbol", "Type", "log_warn",
                    "execute_on_main_thread"}
    assert used <= _exported_names(), used - _exported_names()
    assert used <= set(dir(fake))


def test_bv_methods_the_plugin_calls_exist_in_the_real_api():
    """Every ``bv.<method>(...)`` (also through ``getattr(bv, "...")``) is a real BinaryView member."""
    real = _class(_tree("binaryview.py"), "BinaryView")
    defined = {n.name for n in real.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    called = set()
    for tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "bv":
                called.add(node.func.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and \
                    len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id == "bv" and \
                    isinstance(node.args[1], ast.Constant):
                called.add(node.args[1].value)
    assert {"get_symbols", "define_user_symbol", "store_metadata", "undoable_transaction"} <= called
    assert called <= defined, called - defined


def _fits(node, params):
    assert len(node.args) <= len(params), params
    assert all(k.arg is None or k.arg in params for k in node.keywords), params


def test_plugin_call_sites_fit_the_real_signatures():
    """Positional and keyword arguments of ``bn.<function>(...)`` and ``bn.Type.<method>(...)`` calls fit."""
    targets = {
        "log_debug": ("log.py", None, "log_debug"), "log_info": ("log.py", None, "log_info"),
        "log_warn": ("log.py", None, "log_warn"), "log_error": ("log.py", None, "log_error"),
        "show_message_box": ("interaction.py", None, "show_message_box"),
        "show_markdown_report": ("interaction.py", None, "show_markdown_report"),
        "get_text_line_input": ("interaction.py", None, "get_text_line_input"),
        "Symbol": ("types.py", "Symbol", "__init__"),
        "Settings": ("settings.py", "Settings", "__init__"),
        "QualifiedName": ("types.py", "QualifiedName", "__init__"),
        "FunctionParameter": ("types.py", "FunctionParameter", "__init__"),
    }
    seen = set()
    type_methods = set()
    for tree in _sources():
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            owner = node.func.value
            if isinstance(owner, ast.Name) and owner.id == "bn" and node.func.attr in targets:
                module, cls, function = targets[node.func.attr]
                body = _class(_tree(module), cls).body if cls else _tree(module).body
                real = next(n for n in body if isinstance(n, ast.FunctionDef) and n.name == function)
                _fits(node, [p for p in _real_params(real) if p != "handle"])
                seen.add(node.func.attr)
            elif isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name) and owner.value.id == "bn" \
                    and owner.attr == "Type":
                _fits(node, _real_params(_method("types.py", "Type", node.func.attr)))
                type_methods.add(node.func.attr)
            elif isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name) and owner.value.id == "bn" \
                    and owner.attr == "log" and node.func.attr == "Logger":
                _fits(node, [p for p in _real_params(_method("log.py", "Logger", "__init__")) if p != "handle"])
    assert {"show_message_box", "get_text_line_input", "Symbol", "QualifiedName", "FunctionParameter"} <= seen
    assert {"pointer", "array", "function", "named_type_reference", "int"} <= type_methods


def test_the_demangler_overrides_the_real_hooks():
    from legacy_demangler import bn_adapter

    cls = bn_adapter.demangler_class()
    for name in ("is_mangled_string", "demangle"):
        real = [p for p in _real_params(_method("demangle.py", "Demangler", name)) if p != "handle"]
        ours = _fake_params(getattr(cls, name))[1:]
        assert ours == real, name
