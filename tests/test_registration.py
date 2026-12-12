"""Load the repository's entry point the way Binary Ninja does: as a package with an arbitrary name."""

from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path

import binaryninja as bn
import pytest

ROOT = Path(__file__).resolve().parent.parent
MENU = "Legacy Demangler"
EXPECTED_COMMANDS = {
    f"{MENU}\\Demangle All Symbols": "global",
    f"{MENU}\\Demangle Symbol Here": "address",
    f"{MENU}\\Look Up Mangled Name...": "global",
    f"{MENU}\\Look Up Mangled Name Here": "address",
    f"{MENU}\\List Mangled Symbols (Preview)": "global",
    f"{MENU}\\Revert Demangled Names": "global",
}


def load_entry_point(name=None):
    name = name or f"bn_user_plugin_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return name


@pytest.fixture
def unload():
    names = []
    yield names
    for name in names:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[key]


def test_commands_and_the_demangler_registered_under_a_random_package_name(unload):
    name = load_entry_point()
    unload.append(name)
    registered = {c["name"]: c["kind"] for c in bn.PluginCommand.registered}
    assert registered == EXPECTED_COMMANDS
    assert all(callable(c["action"]) and c["description"] for c in bn.PluginCommand.registered)
    plugin = sys.modules[f"{name}.legacy_demangler.plugin"]
    assert sys.modules[f"{name}.legacy_demangler.bn_adapter"] is plugin.adapter
    assert f"{name}.legacy_demangler.core.borland" in sys.modules  # relative imports resolved inside the package
    assert "legacy_demangler.plugin" not in sys.modules or sys.modules["legacy_demangler.plugin"] is not plugin
    assert bn.Settings().contains("legacy_demangler.automaticDemangling")
    (demangler,) = bn.Demangler._registered_demanglers
    assert type(demangler) is plugin._DEMANGLER
    assert type(demangler).__module__ == f"{name}.legacy_demangler.bn_adapter"
    assert bn.demangle_any("bar__3fooFi") is not None


def test_second_register_call_is_a_no_op(unload):
    name = load_entry_point()
    unload.append(name)
    plugin = sys.modules[f"{name}.legacy_demangler.plugin"]
    before = list(bn.PluginCommand.registered)
    assert plugin.register() is False
    assert plugin.register() is False
    assert bn.PluginCommand.registered == before and len(before) == len(EXPECTED_COMMANDS)
    assert len(bn.Demangler._registered_demanglers) == 1


def test_entry_point_is_silent_without_binary_ninja(unload, monkeypatch):
    monkeypatch.setitem(sys.modules, "binaryninja", None)  # "import binaryninja" now raises ImportError
    name = load_entry_point()
    unload.append(name)
    assert bn.PluginCommand.registered == []
    assert f"{name}.legacy_demangler.plugin" not in sys.modules


def test_import_errors_inside_the_plugin_are_not_hidden(unload, monkeypatch):
    # Inside Binary Ninja a broken plugin module must show up in the log, not silently drop the commands.
    name = f"bn_user_plugin_{uuid.uuid4().hex}"
    unload.append(name)
    monkeypatch.setitem(sys.modules, f"{name}.legacy_demangler.core.report", None)
    with pytest.raises(ImportError, match="core.report"):
        load_entry_point(name)
    assert bn.PluginCommand.registered == []


def test_entry_point_imported_as_a_plain_module_is_silent():
    # pytest (--import-mode=importlib) may import the repository's __init__.py as a top-level module
    # without a parent package, so the relative import cannot work there.
    spec = importlib.util.spec_from_file_location("__init__", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    assert not module.__package__
    spec.loader.exec_module(module)
    assert bn.PluginCommand.registered == []
