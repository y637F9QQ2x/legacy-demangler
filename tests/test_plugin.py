"""Command registration and the command wrappers in plugin.py, against the fake API."""

from __future__ import annotations

import importlib
import json

import pytest

from legacy_demangler import bn_adapter as adapter
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI
from legacy_demangler.core.options import KEY_AUTOMATIC, SCHEME_KEYS, SETTINGS, Options

MENU = "Legacy Demangler\\"
EXPECTED_COMMANDS = [
    ("global", MENU + "Demangle All Symbols"),
    ("address", MENU + "Demangle Symbol Here"),
    ("global", MENU + "Look Up Mangled Name..."),
    ("address", MENU + "Look Up Mangled Name Here"),
    ("global", MENU + "List Mangled Symbols (Preview)"),
    ("global", MENU + "Revert Demangled Names"),
]


@pytest.fixture
def plugin(bn):
    module = importlib.reload(importlib.import_module("legacy_demangler.plugin"))
    yield module
    module._REGISTERED = False
    module._DEMANGLER = None


def _view(bn, names, start=0x1000, platform="linux-x86"):
    bv = bn.FakeBinaryView(b"\0" * 0x1000, start=start)
    bv.platform = bn.make_platform(platform) if platform else None
    for index, name in enumerate(names):
        bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, start + index * 0x10, name))
    return bv


def _action(bn, name):
    return bn.PluginCommand.find(MENU + name)


# ------------------------------------------------------------ registration


def test_register_once(bn, plugin):
    assert plugin.register() is True
    assert plugin.register() is False
    assert [(entry["kind"], entry["name"]) for entry in bn.PluginCommand.registered] == EXPECTED_COMMANDS
    assert set(bn.Settings.schema) == {key for key, _ in SETTINGS}
    assert bn.Settings.groups == {"legacy_demangler": "Legacy Demangler"}
    assert len(bn.Demangler._registered_demanglers) == 1
    assert plugin._DEMANGLER is not None


def test_command_table_matches_registration(bn, plugin):
    plugin.register()
    table = plugin.command_table()
    assert [(kind, name) for kind, name, _, _, _ in table] == EXPECTED_COMMANDS
    assert all(description for _, _, description, _, _ in table)
    descriptions = {name: description for _, name, description, _, _ in table}
    assert "changes nothing" in descriptions[MENU + "Look Up Mangled Name..."]
    assert "changes nothing" in descriptions[MENU + "List Mangled Symbols (Preview)"]


def test_automatic_demangler_follows_the_setting_without_restart(bn, plugin):
    bn.Settings().register_group("legacy_demangler", "Legacy Demangler")
    for key, properties in SETTINGS:
        bn.Settings().register_setting(key, json.dumps(properties))
    bn.Settings().set_bool(KEY_AUTOMATIC, False)
    plugin._register_demangler()
    # Registered anyway: it reads the setting while demangling.
    assert len(bn.Demangler._registered_demanglers) == 1
    assert bn.demangle_any("bar__3fooFi") is None


def test_no_schemes_means_nothing_is_demangled(bn, plugin):
    plugin._register_settings()
    for key in SCHEME_KEYS.values():
        bn.Settings().set_bool(key, False)
    plugin._register_demangler()
    assert bn.demangle_any("bar__3fooFi") is None


def test_missing_demangler_interface_is_logged(bn, plugin, monkeypatch):
    monkeypatch.delattr(bn, "Demangler")
    plugin._register_demangler()
    assert bn.log.find("warn", "no Demangler interface")


def test_rejected_registration_is_logged(bn, plugin, monkeypatch):
    original = adapter.demangler_class

    def rejected(*args):
        cls = original(*args)
        cls.register = classmethod(lambda c: False)
        return cls

    monkeypatch.setattr(adapter, "demangler_class", rejected)
    plugin._register_demangler()
    assert bn.log.find("warn", "rejected the automatic demangler")
    monkeypatch.setattr(adapter, "demangler_class", lambda *args: 1 / 0)
    plugin._register_demangler()
    assert bn.log.find("error", "could not register the automatic demangler")


def test_root_entry_point_registers(bn):
    """Binary Ninja imports the plugin folder as a package under its own name."""
    import importlib.util
    import os
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    package = "bn_user_plugin_legacy_demangler"
    spec = importlib.util.spec_from_file_location(
        package, os.path.join(root, "__init__.py"), submodule_search_locations=[root]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[package] = module
    try:
        spec.loader.exec_module(module)
        assert bn.PluginCommand.names() == [name for _, name in EXPECTED_COMMANDS]
        assert len(bn.Demangler._registered_demanglers) == 1
    finally:
        for name in [name for name in sys.modules if name == package or name.startswith(package + ".")]:
            del sys.modules[name]


# ---------------------------------------------------------------- commands


def test_demangle_symbols_command(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi", "foo__Fi", "main"])
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert len(bn.BackgroundTaskThread.started) == 1
    assert bn.BackgroundTaskThread.started[0].finished
    text = bn.message_boxes[-1]["text"]
    assert text.startswith("Renamed 2 symbols (2 CodeWarrior).")
    assert "written as" not in text  # CodeWarrior names have only one rendering
    assert text.endswith("Use Undo or Revert Demangled Names to restore the previous names.")
    assert adapter.has_state(bv)
    assert not adapter.session_lock(bv).locked()


def test_demangle_symbols_command_without_matches(bn, plugin):
    plugin.register()
    bv = _view(bn, ["main"])
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert bn.message_boxes[-1]["text"] == (
        "Examined 1 symbol; none has a Borland, Delphi or CodeWarrior mangled name in an enabled scheme."
    )


def test_demangle_symbols_command_explains_automatic_names(bn, plugin):
    plugin.register()
    bv = _view(bn, [])
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "foo::bar(int)", "foo::bar(int)", "bar__3fooFi"))
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert bn.message_boxes[-1]["text"] == (
        "Examined 1 symbol; 1 mangled name is already demangled this way, so nothing was renamed."
    )


def test_demangle_symbols_command_cancelled(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    bn.BackgroundTaskThread.cancel_after_polls = 0
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert bn.log.find("info", "Demangle All Symbols cancelled; no names were changed")
    assert bn.message_boxes == []
    assert not adapter.has_state(bv)
    assert not adapter.session_lock(bv).locked()


def test_busy_file_is_refused(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    lock = adapter.session_lock(bv)
    lock.acquire()
    try:
        _action(bn, "Demangle All Symbols")["action"](bv)
    finally:
        lock.release()
    assert "still running" in bn.message_boxes[-1]["text"]
    assert bn.message_boxes[-1]["icon"] == bn.MessageBoxIcon.ErrorIcon
    assert not adapter.has_state(bv)


def test_demangle_symbol_here_command(bn, plugin):
    plugin.register()
    bv = _view(bn, ["main", "bar__3fooFi"])
    entry = _action(bn, "Demangle Symbol Here")
    assert entry["is_valid"](bv, 0x1000) is False
    assert entry["is_valid"](bv, 0x1010) is True
    assert entry["is_valid"](None, 0x1010) is False  # never raises
    entry["action"](bv, 0x1010)
    assert bn.log.find("info", "0x1010: foo::bar(int) [CodeWarrior]")
    entry["action"](bv, 0x1000)
    assert bn.message_boxes[-1]["text"] == "No symbol with a legacy mangled name is defined at or referenced from 0x1000."
    # Asking again explains why nothing happens.
    entry["action"](bv, 0x1010)
    assert bn.message_boxes[-1]["text"] == (
        "Nothing to rename at 0x1010: bar__3fooFi was skipped because it is already demangled this way."
    )


def test_demangle_symbol_here_from_a_call(bn, plugin):
    plugin.register()
    bv = _view(bn, ["main", "bar__3fooFi", "__dt__3fooFv"])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1020, "my_dtor", "my_dtor", "__dt__3fooFv"))
    bv.add_code_ref(0x1004, 0x1010)
    bv.add_code_ref(0x1004, 0x1020)
    entry = _action(bn, "Demangle Symbol Here")
    assert entry["is_valid"](bv, 0x1004) is True
    entry["action"](bv, 0x1004)
    assert bn.log.find("info", "0x1010: foo::bar(int) [CodeWarrior]")
    assert bn.log.find("info", "0x1004: skipped __dt__3fooFv because it was named by the user")


def test_look_up_name_command(bn, plugin):
    plugin.register()
    bv = _view(bn, [])
    entry = _action(bn, "Look Up Mangled Name...")
    bn.queue_answers("get_text_line_input", "  @note@raise$qv  ")
    entry["action"](bv)
    assert bn.interaction_calls[-1] == ("get_text_line_input", ("Mangled name:", "Legacy Demangler: Look Up Mangled Name"))
    report = bn.reports[-1]
    assert report["title"] == "Look Up Mangled Name"
    assert report["view"] is bv  # opened for the view
    assert "note::raise()" in report["plaintext"]
    assert "(chosen by default)" in report["plaintext"]
    # Dismissed or empty prompts do nothing.
    count = len(bn.reports)
    bn.queue_answers("get_text_line_input", None, "   ")
    entry["action"](bv)
    entry["action"](bv)
    assert len(bn.reports) == count and bn.message_boxes == []


def test_look_up_name_command_headless_logs(bn, plugin):
    plugin.register()
    bn.set_ui_enabled(False)
    bn.queue_answers("get_text_line_input", "foo__Fi")
    _action(bn, "Look Up Mangled Name...")["action"](_view(bn, []))
    assert bn.reports == []
    assert bn.log.find("info", "foo(int)")


def test_look_up_name_without_a_view_report(bn, plugin):
    plugin.register()

    class Bare:
        file = None

    bn.queue_answers("get_text_line_input", b"foo__Fi")
    _action(bn, "Look Up Mangled Name...")["action"](Bare())
    assert bn.reports[-1]["title"] == "Look Up Mangled Name" and "view" not in bn.reports[-1]


def test_look_up_name_here(bn, plugin):
    plugin.register()
    bv = _view(bn, ["main", "get__2T1"])
    entry = _action(bn, "Look Up Mangled Name Here")
    assert entry["is_valid"](bv, 0x1010) and not entry["is_valid"](bv, 0x1000)
    entry["action"](bv, 0x1010)
    plain = bn.reports[-1]["plaintext"]
    assert plain.startswith("Input: get__2T1")
    assert plain.splitlines()[1:] == ["CodeWarrior (chosen by default): T1::get"]
    entry["action"](bv, 0x1000)
    assert "No symbol with a legacy mangled name" in bn.message_boxes[-1]["text"]


def test_preview_command(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi", "main"])
    _action(bn, "List Mangled Symbols (Preview)")["action"](bv)
    report = bn.reports[-1]
    assert report["title"] == "Legacy Demangler: Mangled Symbols"
    assert report["view"] is bv
    assert "foo::bar(int)" in report["contents"] and "foo::bar(int)" in report["plaintext"]
    assert "(binaryninja://?expr=0x1000)" in report["contents"]
    assert "will be renamed" in report["contents"]
    assert not adapter.has_state(bv)


def test_preview_command_cancelled(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    bn.BackgroundTaskThread.cancel_after_polls = 0
    _action(bn, "List Mangled Symbols (Preview)")["action"](bv)
    assert bn.log.find("info", "List Mangled Symbols (Preview) cancelled; nothing was changed.")
    assert bn.reports == []


def test_revert_command(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    revert = _action(bn, "Revert Demangled Names")
    assert revert["is_valid"](bv) is False
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert revert["is_valid"](bv) is True
    revert["action"](bv)
    assert bn.message_boxes[-1]["text"] == "Restored 2 original names."
    assert revert["is_valid"](bv) is False
    assert all(sym.auto for sym in bv.get_symbols())


def test_revert_command_reports_types(bn, plugin):
    plugin.register()
    bv = _view(bn, ["foo<i>__Fi_v"])  # a template function: its name encodes the return type
    bv.add_function(0x1000)
    # An import table entry of a template function gets a pointer to its prototype.
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.ImportAddressSymbol, 0x1100, "qux<i>__Fi_v@IAT", "qux<i>__Fi_v@IAT", "qux<i>__Fi_v"))
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert "Applied 2 types." in bn.message_boxes[-1]["text"]
    _action(bn, "Revert Demangled Names")["action"](bv)
    assert bn.message_boxes[-1]["text"] == (
        "Restored 2 original names. Removed 1 variable type. 1 function prototype set by Legacy Demangler was kept: "
        "Binary Ninja cannot remove a user prototype (use Undo right after a command to discard them)."
    )


def test_unexpected_errors_are_reported(bn, plugin, monkeypatch):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(adapter, "revert", boom)
    _action(bn, "Revert Demangled Names")["action"](bv)
    assert "failed unexpectedly: boom" in bn.message_boxes[-1]["text"]
    assert bn.log.find("error", "Traceback")
    assert not adapter.session_lock(bv).locked()


def test_background_errors_are_reported(bn, plugin, monkeypatch):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])

    def boom(*args, **kwargs):
        raise RuntimeError("worker failed")

    monkeypatch.setattr(adapter, "collect_report", boom)
    _action(bn, "List Mangled Symbols (Preview)")["action"](bv)
    assert "List Mangled Symbols (Preview) failed unexpectedly: worker failed" in bn.message_boxes[-1]["text"]
    assert not adapter.session_lock(bv).locked()


def test_expected_errors_in_background_tasks_are_not_reported_as_unexpected(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    record = json.dumps({"version": 2, "applied": []})
    bv.store_metadata(adapter.STATE_KEY, record)
    _action(bn, "Demangle All Symbols")["action"](bv)
    text = bn.message_boxes[-1]["text"]
    assert text.startswith("Demangle All Symbols: ") and "newer Legacy Demangler" in text
    assert "failed unexpectedly" not in text
    assert not bn.log.find("error", "Traceback")
    assert bv.metadata_store[adapter.STATE_KEY] == record
    assert not adapter.session_lock(bv).locked()


# ------------------------------------------------------------------ messages


def _summary(**values):
    return adapter.ApplySummary(**values)


def test_summary_when_schemes_are_off(plugin):
    text = plugin._summary_text(_summary(examined=4, schemes_enabled=False))
    assert text.startswith("All schemes are turned off (Settings > Legacy Demangler")


def test_summary_with_skipped_names(plugin):
    text = plugin._summary_text(_summary(examined=3, skipped_user=1, skipped_other=2))
    assert text == (
        "Examined 3 symbols; nothing was renamed. Skipped 1 mangled name named by the user and 2 mangled names "
        "that came from another source (debug information or another demangler)."
    )


def test_summary_with_everything(plugin):
    summary = _summary(
        examined=10,
        renamed=5,
        unchanged=2,
        comments=3,
        types=4,
        replaced_automatic=1,
        skipped_user=1,
        by_scheme={DELPHI: 3, CODEWARRIOR: 2},
        preferences={"borland": DELPHI},
    )
    text = plugin._summary_text(summary, Options())
    assert text.startswith("Renamed 5 symbols (2 CodeWarrior, 3 Delphi).")
    assert "1 name from automatic demangling was made consistent with the rest of the binary." in text
    assert "Applied 4 types. Added 3 comments. 2 names already matched." in text
    assert "Skipped 1 mangled name named by the user." in text
    assert "Borland-mangled names are written as Delphi paths (chosen from this binary's names)." in text
    styled = plugin._summary_text(
        _summary(examined=1, renamed=1, by_scheme={BORLAND: 1}, preferences={"borland": BORLAND}),
        Options(borland_style=BORLAND),
    )
    assert "written as C++ signatures (chosen by the Borland Name Style setting)." in styled
    # A preference recorded by the first release for the removed GNU v2 scheme is never mentioned.
    legacy = plugin._summary_text(
        _summary(examined=1, renamed=1, by_scheme={CODEWARRIOR: 1}, preferences={"cfront": "gnu_v2"}), Options()
    )
    assert "GNU" not in legacy and "written as" not in legacy


def test_summaries_report_skipped_symbols_and_malformed_record_entries(plugin):
    text = plugin._summary_text(_summary(examined=2, renamed=1, by_scheme={CODEWARRIOR: 1}, truncated=True))
    assert f"Only the first {adapter.MAX_SYMBOLS:,} symbols of the view were examined" in text
    text = plugin._summary_text(_summary(examined=2, unreadable_entries=3))
    assert "Ignored at least 3 malformed entries of the stored record" in text
    assert "Ignored at least 1 malformed entry of" in plugin._summary_text(_summary(unreadable_entries=1))
    plain = plugin._summary_text(_summary(examined=2, renamed=1, by_scheme={CODEWARRIOR: 1}))
    assert "Only the first" not in plain and "malformed" not in plain
    reverted = plugin._revert_text(adapter.RevertSummary(restored=2, unreadable_entries=2))
    assert reverted.startswith("Restored 2 original names.")
    assert "Ignored at least 2 malformed entries of the stored record" in reverted


# ------------------------------------------------- annotations, background work


def _automatic(bn, bv, address, raw):
    from legacy_demangler.core.plan import demangle_one

    result = demangle_one(raw, Options())
    name = result.separator.join(adapter.automatic_name(result, True))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, address, name, name, raw))


def test_demangle_all_reports_annotations_of_automatic_names(bn, plugin):
    plugin.register()
    bn.Settings().set_bool("legacy_demangler.addComments", True)
    bv = _view(bn, [])
    _automatic(bn, bv, 0x1000, "foo<i>__Fi_v")
    bv.add_function(0x1000)
    _action(bn, "Demangle All Symbols")["action"](bv)
    assert bn.message_boxes[-1]["text"] == (
        "Examined 1 symbol; 1 mangled name is already demangled this way, so nothing was renamed. "
        "Applied 1 type. Added 1 comment. Use Undo or Revert Demangled Names to remove them."
    )
    assert bv.get_comment_at(0x1000) == "void foo<int>(int)"
    _action(bn, "Revert Demangled Names")["action"](bv)
    # The automatic name stays; only the comment the command added goes.
    assert bn.message_boxes[-1]["text"].startswith("Removed 1 comment. 1 function prototype set by Legacy Demangler")


def test_demangle_symbol_here_runs_in_the_background_and_reports_annotations(bn, plugin):
    plugin.register()
    bn.Settings().set_bool("legacy_demangler.addComments", True)
    bv = _view(bn, [])
    _automatic(bn, bv, 0x1000, "foo<i>__Fi_v")
    entry = _action(bn, "Demangle Symbol Here")
    entry["action"](bv, 0x1000)
    assert bn.BackgroundTaskThread.started and bn.BackgroundTaskThread.started[-1].finished
    assert bn.log.find("info", "0x1000: void foo<int>(int) [CodeWarrior] (already named; comment or type added)")
    assert not adapter.session_lock(bv).locked()
    # Busy while another operation holds the file.
    lock = adapter.session_lock(bv)
    lock.acquire()
    try:
        entry["action"](bv, 0x1000)
    finally:
        lock.release()
    assert "still running" in bn.message_boxes[-1]["text"]


def test_demangle_symbol_here_cancelled(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    bn.BackgroundTaskThread.cancel_after_polls = 0
    _action(bn, "Demangle Symbol Here")["action"](bv, 0x1000)
    assert bn.log.find("info", "Demangle Symbol Here cancelled; nothing was changed.")
    assert not adapter.has_state(bv) and not adapter.session_lock(bv).locked()


def test_look_up_uses_the_whole_binary_and_does_not_lock_the_file(bn, plugin):
    plugin.register()
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Forms@Application"])  # a Delphi linker procedure
    lock = adapter.session_lock(bv)
    lock.acquire()  # e.g. Demangle All Symbols still running: a lookup changes nothing
    try:
        _action(bn, "Look Up Mangled Name Here")["action"](bv, 0x1010)
    finally:
        lock.release()
    assert "Delphi (chosen for this binary): Forms.Application" in bn.reports[-1]["plaintext"]


# ------------------------------------------------------------- root entry point


def _load_root(name, submodules=True):
    import importlib.util
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    locations = [root] if submodules else None
    spec = importlib.util.spec_from_file_location(name, os.path.join(root, "__init__.py"), submodule_search_locations=locations)
    module = importlib.util.module_from_spec(spec)
    return spec, module


def _forget(prefix):
    import sys

    for name in [name for name in sys.modules if name == prefix or name.startswith(prefix + ".")]:
        del sys.modules[name]


def test_root_entry_point_without_binary_ninja_is_silent(bn, monkeypatch):
    import sys

    package = "bn_user_plugin_legacy_demangler_nobn"
    monkeypatch.setitem(sys.modules, "binaryninja", None)  # no Binary Ninja
    spec, module = _load_root(package)
    sys.modules[package] = module
    try:
        spec.loader.exec_module(module)
    finally:
        _forget(package)
    assert bn.PluginCommand.names() == []


def test_root_entry_point_reports_other_import_errors(bn, monkeypatch):
    import sys

    package = "bn_user_plugin_legacy_demangler_broken"
    monkeypatch.setitem(sys.modules, package + ".legacy_demangler.plugin", None)  # a missing submodule
    spec, module = _load_root(package)
    sys.modules[package] = module
    try:
        with pytest.raises(ModuleNotFoundError) as info:
            spec.loader.exec_module(module)
    finally:
        _forget(package)
    assert info.value.name == package + ".legacy_demangler.plugin"
    assert bn.PluginCommand.names() == []


def test_root_file_loaded_as_a_lone_module_does_nothing(bn):
    spec, module = _load_root("__init__", submodules=False)
    spec.loader.exec_module(module)
    assert bn.PluginCommand.names() == []


# ------------------------------------------------------------- revert, settings


def test_revert_runs_in_the_background(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    _action(bn, "Demangle All Symbols")["action"](bv)
    started = len(bn.BackgroundTaskThread.started)
    _action(bn, "Revert Demangled Names")["action"](bv)
    assert len(bn.BackgroundTaskThread.started) == started + 1
    task = bn.BackgroundTaskThread.started[-1]
    assert task.finished and task.can_cancel
    assert "Legacy Demangler: restoring names (0/2)" in task.progress_history
    assert bn.message_boxes[-1]["text"] == "Restored 2 original names."
    assert all(sym.auto for sym in bv.get_symbols())
    assert not adapter.session_lock(bv).locked()


def test_revert_cancelled(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    _action(bn, "Demangle All Symbols")["action"](bv)
    names = {sym.raw_name: sym.short_name for sym in bv.get_symbols()}
    record = bv.metadata_store[adapter.STATE_KEY]
    messages = len(bn.message_boxes)
    bn.BackgroundTaskThread.cancel_after_polls = 0
    _action(bn, "Revert Demangled Names")["action"](bv)
    assert bn.log.find("info", "Revert Demangled Names cancelled; nothing was changed.")
    assert len(bn.message_boxes) == messages
    assert {sym.raw_name: sym.short_name for sym in bv.get_symbols()} == names
    assert bv.metadata_store[adapter.STATE_KEY] == record
    assert not adapter.session_lock(bv).locked()


def test_revert_refuses_a_busy_file(bn, plugin):
    plugin.register()
    bv = _view(bn, ["bar__3fooFi"])
    _action(bn, "Demangle All Symbols")["action"](bv)
    lock = adapter.session_lock(bv)
    lock.acquire()
    try:
        _action(bn, "Revert Demangled Names")["action"](bv)
    finally:
        lock.release()
    assert "still running" in bn.message_boxes[-1]["text"]
    assert adapter.has_state(bv)


def test_settings_that_already_exist_are_not_reported(bn, plugin, monkeypatch):
    settings = bn.Settings()
    settings.register_group("legacy_demangler", "Legacy Demangler")
    key, properties = SETTINGS[0]
    assert settings.register_setting(key, json.dumps(properties))  # e.g. a second copy of the plugin
    broken = ("legacy_demangler.broken", {"title": "Broken", "type": "nonsense", "description": "x"})
    monkeypatch.setattr(plugin, "SETTINGS", tuple(SETTINGS) + (broken,))
    plugin.register()
    warnings = bn.log.find("warn", "could not register setting")
    assert warnings == ["could not register setting legacy_demangler.broken"]
    assert set(bn.Settings.schema) == {key for key, _ in SETTINGS}
