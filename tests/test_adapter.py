"""Binary Ninja adapter, exercised against the fake API."""

from __future__ import annotations

import json

import pytest

from legacy_demangler import bn_adapter as adapter
from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI
from legacy_demangler.core.options import KEY_ADD_COMMENTS, KEY_BORLAND_STYLE, SCHEME_KEYS, SETTINGS, Options


def _view(bn, names, *, start=0x1000, step=0x10, sym_type=None):
    bv = bn.FakeBinaryView(b"\0" * 0x1000, start=start)
    sym_type = bn.SymbolType.FunctionSymbol if sym_type is None else sym_type
    for index, name in enumerate(names):
        bv.define_auto_symbol(bn.Symbol(sym_type, start + index * step, name))
    return bv


def _by_raw(bv):
    return {sym.raw_name: sym for sym in bv.get_symbols()}


def _register_settings(bn):
    settings = bn.Settings()
    settings.register_group("legacy_demangler", "Legacy Demangler")
    for key, properties in SETTINGS:
        assert settings.register_setting(key, json.dumps(properties)), key
    return settings


# ------------------------------------------------------------------ settings


def test_read_options_defaults_without_schema(bn):
    assert adapter.read_options() == Options()


def test_read_options_reads_settings(bn):
    settings = _register_settings(bn)
    assert adapter.read_options() == Options()
    settings.set_bool(SCHEME_KEYS[CODEWARRIOR], False)
    settings.set_bool(KEY_ADD_COMMENTS, True)
    settings.set_string(KEY_BORLAND_STYLE, DELPHI)
    options = adapter.read_options()
    assert CODEWARRIOR not in options.schemes
    assert options.add_comments is True
    assert options.borland_style == DELPHI


# -------------------------------------------------------- demangle symbols


def test_demangle_symbols_renames_and_records(bn):
    bv = _view(bn, ["bar__3fooFi", "__dt__3fooFv", "foo__Fi", "main", "@note@raise$qv"])
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.examined == 5
    assert summary.renamed == 4
    assert summary.comments == 0
    assert summary.by_scheme == {CODEWARRIOR: 3, BORLAND: 1}
    # A __cdecl member function is C++Builder code: Borland names are written as C++.
    assert summary.preferences == {"borland": BORLAND}
    symbols = _by_raw(bv)
    assert symbols["bar__3fooFi"].short_name == "foo::bar"
    assert symbols["bar__3fooFi"].full_name == "foo::bar(int)"
    assert symbols["bar__3fooFi"].auto is False
    assert symbols["__dt__3fooFv"].short_name == "foo::~foo"
    assert symbols["@note@raise$qv"].full_name == "note::raise()"
    assert symbols["main"].short_name == "main" and symbols["main"].auto is True
    # One undo step, symbols modified in bulk.
    assert bv.events == [("transaction_begin", None), ("bulk_begin", None), ("bulk_end", None), ("transaction_commit", None)]
    assert len(bv.undo_stack) == 1
    assert adapter.has_state(bv)
    entries, preferences = adapter.load_state(bv)
    assert {entry.raw_name for entry in entries} == {"bar__3fooFi", "__dt__3fooFv", "foo__Fi", "@note@raise$qv"}
    assert preferences == {"borland": BORLAND}


def test_demangle_symbols_comments_only_where_empty(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    bv.set_comment_at(0x1010, "keep me")
    summary = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert summary.comments == 1
    assert bv.get_comment_at(0x1000) == "foo::bar(int)"
    assert bv.get_comment_at(0x1010) == "keep me"


def test_demangle_symbols_respects_enabled_schemes(bn):
    bv = _view(bn, ["bar__3fooFi", "@note@raise$qv", "@Forms@Application"])
    summary = adapter.demangle_symbols(bv, Options(schemes=(DELPHI,)))
    assert summary.by_scheme == {DELPHI: 2}
    symbols = _by_raw(bv)
    assert symbols["@Forms@Application"].short_name == "Forms.Application"
    assert symbols["bar__3fooFi"].auto is True


def test_demangle_symbols_skips_user_and_already_demangled(bn):
    bv = _view(bn, [])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "bar__3fooFi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1010, "foo", "foo(int)", "foo__Fi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.LocalLabelSymbol, 0x1020, "baz__3fooFi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1030, "_Z3foov"))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 0
    assert bv.symbol_calls == [("define_user_symbol", bv.symbol_calls[0][1])]  # only the setup call
    assert not adapter.has_state(bv)


def test_demangle_symbols_keeps_iat_suffix(bn):
    bv = _view(bn, [])
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.ImportAddressSymbol, 0x1000, "bar__3fooFi@IAT", "bar__3fooFi@IAT", "bar__3fooFi"))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 1
    sym = _by_raw(bv)["bar__3fooFi"]
    assert sym.short_name == "foo::bar@IAT"
    assert sym.full_name == "foo::bar(int)@IAT"
    assert sym.type == bn.SymbolType.ImportAddressSymbol


def test_demangle_symbols_cancel_rolls_back(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    with pytest.raises(Cancelled):
        adapter.demangle_symbols(bv, Options(), is_cancelled=lambda: True)
    assert all(sym.auto for sym in bv.get_symbols())
    assert not adapter.has_state(bv)


def test_demangle_symbols_reports_progress(bn):
    bv = _view(bn, ["bar__3fooFi"])
    seen = []
    adapter.demangle_symbols(bv, Options(), progress=seen.append)
    # Name resolution and the rename phase report separately.
    assert "Legacy Demangler: reading names (100%)" in seen
    assert seen[-1] == "Legacy Demangler: updating symbols (1/1)"


def test_demangle_symbols_nothing_to_do(bn):
    bv = _view(bn, ["main", "printf"])
    summary = adapter.demangle_symbols(bv, Options())
    assert (summary.examined, summary.renamed) == (2, 0)
    assert bv.undo_stack == []


# ----------------------------------------------------------- single symbol


def test_demangle_symbol_at(bn):
    bv = _view(bn, ["main", "foo__Fi"])
    assert not adapter.has_mangled_symbol_at(bv, 0x1000, Options())
    assert adapter.has_mangled_symbol_at(bv, 0x1010, Options())
    nothing = adapter.demangle_symbol_at(bv, 0x1000, Options())
    assert nothing.renamed == [] and nothing.skipped == []
    found = adapter.demangle_symbol_at(bv, 0x1010, Options())
    assert len(found.renamed) == 1
    _, result = found.renamed[0]
    assert result.scheme == CODEWARRIOR
    assert _by_raw(bv)["foo__Fi"].full_name == "foo(int)"
    # Still offered (to explain), but nothing is left to do.
    assert adapter.has_mangled_symbol_at(bv, 0x1010, Options())
    again = adapter.demangle_symbol_at(bv, 0x1010, Options())
    assert again.renamed == [] and again.skipped == [("foo__Fi", "it is already demangled this way")]
    assert len(adapter.load_state(bv)[0]) == 1


def test_demangle_symbol_at_uses_recorded_preferences(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Classes@TList@Add$qqrpv"])
    adapter.demangle_symbols(bv, Options())  # records Delphi paths
    # The C++Builder runtime would now vote for C++ signatures, but the recorded choice wins.
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "___CPPdebugHook"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1110, "@Unit1@TForm1@Button1Click$qqrp14System@TObject"))
    _, result = adapter.demangle_symbol_at(bv, 0x1110, Options()).renamed[0]
    assert result.scheme == DELPHI
    assert result.full == "Unit1.TForm1.Button1Click(TObject)"


# ------------------------------------------------------------------ revert


def test_revert_restores_names_and_comments(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi", "@note@raise$qv"])
    adapter.demangle_symbols(bv, Options(add_comments=True))
    bv.set_comment_at(0x1010, "edited by the user")
    summary = adapter.revert(bv)
    assert (summary.restored, summary.changed_since, summary.comments) == (3, 0, 2)
    assert all(sym.auto and sym.short_name == sym.raw_name for sym in bv.get_symbols())
    assert bv.get_comment_at(0x1000) == ""
    assert bv.get_comment_at(0x1010) == "edited by the user"
    assert not adapter.has_state(bv)


def test_revert_keeps_names_changed_since(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    adapter.demangle_symbols(bv, Options())
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "my_name", "my_name", "bar__3fooFi"))
    summary = adapter.revert(bv)
    assert (summary.restored, summary.changed_since) == (1, 1)
    assert _by_raw(bv)["bar__3fooFi"].short_name == "my_name"


def test_revert_without_state(bn):
    bv = _view(bn, ["foo__Fi"])
    assert adapter.revert(bv) == adapter.RevertSummary()


def test_corrupt_state_is_ignored(bn):
    bv = _view(bn, ["foo__Fi"])
    bv.store_metadata(adapter.STATE_KEY, "{not json")
    assert adapter.load_state(bv) == ([], {})
    assert bn.log.find("warn", "ignoring the stored record")
    assert not adapter.has_state(bv)


# ------------------------------------------------------------------ report


def test_collect_report_lists_every_mangled_name(bn):
    bv = _view(bn, ["bar__3fooFi", "main", "@note@raise$qv"])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "baz__3fooFi"))
    markdown, plain, count = adapter.collect_report(bv, Options())
    assert count == 3
    assert "foo::bar(int)" in plain and "note::raise()" in plain and "foo::baz(int)" in plain
    assert "main" not in plain.replace("Legacy Demangler", "")
    assert markdown.startswith("# Legacy Demangler: Mangled Symbols\n")
    assert (
        "| [0x1000](binaryninja://?expr=0x1000) | CodeWarrior | `bar__3fooFi` | `foo::bar(int)` | `bar__3fooFi` | will be renamed |"
        in markdown
    )
    assert "| `baz__3fooFi` | named by the user, skipped |" in markdown
    assert "3 mangled symbols: 2 will be renamed, 1 named by the user, skipped." in markdown
    # Reporting never changes the view.
    assert bv.undo_stack == [] and all(sym.short_name == sym.raw_name for sym in bv.get_symbols())


def test_describe_name(bn):
    markdown, plain, found = adapter.describe_name("  @Classes@TList@Add$qqrpv  ", Options())
    assert [result.scheme for result in found] == [DELPHI, BORLAND]
    assert "Classes.TList.Add" in plain and "__fastcall Classes::TList::Add(void *)" in plain
    _, plain, found = adapter.describe_name("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND))
    assert found[0].scheme == BORLAND
    _, _, found = adapter.describe_name("main", Options())
    assert found == []


# --------------------------------------------------------- automatic mode


def test_automatic_name():
    from legacy_demangler.core.plan import demangle_one

    result = demangle_one("bar__3fooFi")
    assert adapter.automatic_name(result, False) == ["foo", "bar"]
    assert adapter.automatic_name(result, True) == ["foo", "bar(int)"]


def test_demangler_class_dispatch(bn):
    cls = adapter.demangler_class(Options())
    assert cls.name == "LegacyDemangler"
    assert cls.register() is True
    assert bn.demangle_any("_Z3foov") is None
    assert bn.demangle_any("main") is None
    result = bn.demangle_any("@Classes@TList@Add$qqrpv")
    assert result is not None and result.type is None
    assert str(result.name) == "Classes.TList.Add(Pointer)"
    result = bn.demangle_any("bar__3fooFi")
    assert result.name.name == ["foo", "bar(int)"]
    demangler = bn.Demangler._registered_demanglers[-1]
    assert demangler.is_mangled_string("@Forms@Application")
    assert not demangler.is_mangled_string("W?a$ni")  # Watcom names are no longer demangled
    assert not demangler.is_mangled_string(None)
    assert not demangler.is_mangled_string("x" * 20000)
    assert demangler.demangle(12345) is None


def test_demangler_class_without_parameters(bn):
    cls = adapter.demangler_class(Options(automatic_parameters=False, schemes=(CODEWARRIOR,)))
    cls.register()
    assert bn.demangle_any("bar__3fooFi").name.name == ["foo", "bar"]
    assert bn.demangle_any("@note@raise$qv") is None


# ----------------------------------------------------------------- helpers


def test_session_lock_is_per_file(bn):
    first, second = _view(bn, []), _view(bn, [])
    assert adapter.session_lock(first) is adapter.session_lock(first)
    assert adapter.session_lock(first) is not adapter.session_lock(second)


def test_get_logger_is_tagged(bn):
    bv = _view(bn, [])
    adapter.get_logger(bv).log_info("hello")
    assert ("info", adapter.LOGGER_NAME, "hello") in bn.log.messages
    assert (bv.file.session_id, adapter.LOGGER_NAME) in bn.log.Logger.created


# ------------------------------------------------- names no rendering can write

#: 71 characters whose Borland rendering would pass the output cap.
AMPLIFIED = "@f$q" + "pq" * 6 + "i" + "t1t1t1$v" * 6 + "t1" * 3


def test_a_name_too_long_to_render_does_not_break_the_commands(bn):
    bv = _view(bn, ["bar__3fooFi", "@Classes@TList@Add$qqrpv", AMPLIFIED])
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 2
    symbols = _by_raw(bv)
    assert symbols["bar__3fooFi"].short_name == "foo::bar"
    assert symbols["@Classes@TList@Add$qqrpv"].short_name == "Classes.TList.Add"
    assert symbols[AMPLIFIED].auto and symbols[AMPLIFIED].short_name == AMPLIFIED
    _, plain, count = adapter.collect_report(bv, Options())
    assert count == 2 and AMPLIFIED not in plain
    outcome = adapter.demangle_symbol_at(bv, 0x1020, Options())
    assert outcome.renamed == [] and outcome.skipped == []
    assert not adapter.has_mangled_symbol_at(bv, 0x1020, Options())
    _, _, found = adapter.describe_name(AMPLIFIED, Options(), bv=bv)
    assert found == []


# ------------------------------------------------- progress, cancellation, caching


def test_classification_reports_progress_and_can_be_cancelled(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    with pytest.raises(Cancelled):
        adapter.demangle_symbols(bv, Options(), is_cancelled=lambda: True)
    assert bv.symbol_calls == [] and bv.undo_stack == []
    seen = []
    adapter.demangle_symbols(bv, Options(), progress=seen.append)
    assert seen[0] == "Legacy Demangler: classifying symbols (0/2)"
    assert "Legacy Demangler: reading names (100%)" in seen
    assert seen[-1] == "Legacy Demangler: updating symbols (2/2)"
    seen = []
    adapter.collect_report(bv, Options(), progress=seen.append)
    assert "Legacy Demangler: preparing the preview (0/2)" in seen
    with pytest.raises(Cancelled):
        adapter.collect_report(bv, Options(), is_cancelled=lambda: True)


def test_revert_reports_progress_and_can_be_cancelled(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    adapter.demangle_symbols(bv, Options())
    with pytest.raises(Cancelled):
        adapter.revert(bv, is_cancelled=lambda: True)
    # The transaction rolled back: still renamed and still recorded.
    assert not any(sym.auto for sym in bv.get_symbols())
    assert adapter.has_state(bv)
    seen = []
    summary = adapter.revert(bv, progress=seen.append, is_cancelled=lambda: False)
    assert summary.restored == 2
    assert seen == ["Legacy Demangler: restoring names (0/2)"]
    assert all(sym.auto for sym in bv.get_symbols())


def test_has_state_parses_the_record_once(bn, monkeypatch):
    from types import SimpleNamespace

    from legacy_demangler.core import state

    bv = _view(bn, ["bar__3fooFi", "@Forms@Application"])
    adapter.demangle_symbols(bv, Options())
    calls = []

    def loads(text, *args, **kwargs):
        calls.append(1)
        return json.loads(text, *args, **kwargs)

    monkeypatch.setattr(state, "json", SimpleNamespace(loads=loads, dumps=json.dumps))
    # The menu check reads only the count stored beside the record.
    assert adapter.has_state(bv) is True
    assert calls == []
    # A record written without the count (an earlier version) is parsed once.
    bv.remove_metadata(adapter.STATE_COUNT_KEY)
    assert adapter.has_state(bv) is True
    assert len(calls) == 1
    calls.clear()
    entries, preferences = adapter.load_state(bv)
    assert entries and preferences == {"borland": BORLAND}
    assert len(calls) == 1


def test_menu_checks_remember_the_names_they_examined(bn, monkeypatch):
    adapter._is_mangled.cache_clear()
    calls = []
    real = adapter.candidates_for

    def counting(name, options, **kwargs):
        calls.append(name)
        return real(name, options, **kwargs)

    monkeypatch.setattr(adapter, "candidates_for", counting)
    bv = _view(bn, ["main", "bar__3fooFi"])
    try:
        assert adapter.has_mangled_symbol_at(bv, 0x1010, Options())
        assert not adapter.has_mangled_symbol_at(bv, 0x1000, Options())
        assert calls == ["bar__3fooFi", "main"]
        assert adapter.has_mangled_symbol_at(bv, 0x1010, Options())
        assert not adapter.has_mangled_symbol_at(bv, 0x1000, Options())
        assert calls == ["bar__3fooFi", "main"]  # answered from the cache
        # Other options are other questions.
        assert not adapter.has_mangled_symbol_at(bv, 0x1010, Options(schemes=(BORLAND,)))
        assert calls == ["bar__3fooFi", "main", "bar__3fooFi"]
    finally:
        adapter._is_mangled.cache_clear()


# ------------------------------------------------------------ stored record


def test_a_record_from_a_newer_version_is_never_replaced(bn):
    from legacy_demangler.core.errors import StateError

    bv = _view(bn, ["bar__3fooFi"])
    record = json.dumps({"version": 2, "applied": [], "preferences": {}})
    bv.store_metadata(adapter.STATE_KEY, record)
    with pytest.raises(StateError, match="newer Legacy Demangler"):
        adapter.demangle_symbols(bv, Options())
    with pytest.raises(StateError, match="newer Legacy Demangler"):
        adapter.demangle_symbol_at(bv, 0x1000, Options())
    assert bv.metadata_store == {adapter.STATE_KEY: record}
    assert _by_raw(bv)["bar__3fooFi"].auto and bv.symbol_calls == []
    # Reading it is still tolerant.
    assert adapter.load_state(bv) == ([], {})
    assert not adapter.has_state(bv)


def test_an_unreadable_record_is_kept_before_it_is_replaced(bn):
    bv = _view(bn, ["bar__3fooFi"])
    bv.store_metadata(adapter.STATE_KEY, "{not json")
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 1
    assert bv.metadata_store["legacy_demangler.state.unreadable"] == "{not json"
    assert bn.log.find("warn", "legacy_demangler.state.unreadable")
    assert adapter.has_state(bv)
    # A kept record is never overwritten by a later one.
    bv.store_metadata(adapter.STATE_KEY, "{again")
    adapter.demangle_symbols(bv, Options())
    assert bv.metadata_store["legacy_demangler.state.unreadable"] == "{not json"


def test_the_record_limit_is_checked_before_anything_changes(bn, monkeypatch):
    from legacy_demangler.core import state
    from legacy_demangler.core.errors import StateError

    monkeypatch.setattr(state, "MAX_ENTRIES", 1)
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    with pytest.raises(StateError, match="too many renamed symbols"):
        adapter.demangle_symbols(bv, Options())
    assert bv.symbol_calls == [] and bv.undo_stack == []
    assert not adapter.has_state(bv)


def test_a_record_written_by_the_first_release_can_still_be_reverted(bn):
    """Watcom and GNU v2 names that the first release renamed are restored, although they are no longer demangled."""
    bv = _view(bn, [])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "foo::bar", "foo::bar(int)", "bar__3fooi"))
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1010, "a", "int __near a", "W?a$ni"))
    bv.define_user_data_var(0x1010, bn.Type.int(4))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1020, "foo__Fi"))
    record = json.dumps({
        "version": 1,
        "applied": [
            [0x1000, "bar__3fooi", "foo::bar", "foo::bar(int)", "gnu_v2", None],
            [0x1010, "W?a$ni", "a", "int __near a", "watcom", None, ["data", "int32_t"]],
        ],
        "preferences": {"cfront": "gnu_v2"},
    })
    bv.store_metadata(adapter.STATE_KEY, record)
    assert adapter.has_state(bv)
    # A command of this version leaves those names alone and keeps them in the record it writes.
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 1
    assert _by_raw(bv)["bar__3fooi"].short_name == "foo::bar"
    entries, preferences = adapter.load_state(bv)
    assert {entry.raw_name for entry in entries} == {"bar__3fooi", "W?a$ni", "foo__Fi"}
    assert preferences == {}
    reverted = adapter.revert(bv)
    assert (reverted.restored, reverted.changed_since, reverted.types_removed) == (3, 0, 1)
    assert all(sym.short_name == sym.raw_name for sym in bv.get_symbols())
    assert bv.get_data_var_at(0x1010) is None
    assert not adapter.has_state(bv)


# ------------------------------------------------- malformed record entries


_MALFORMED = [[1, 2], [0x2000, "x__Fi", "x", "x(int)", "no-such-scheme", None]]


def _record_with_malformed_entries():
    good = [0x1000, "bar__3fooFi", "foo::bar", "foo::bar(int)", "codewarrior", None]
    return json.dumps({"version": 1, "applied": [good] + _MALFORMED, "preferences": {}})


def test_malformed_record_entries_are_kept_by_every_command_that_writes(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    bv.store_metadata(adapter.STATE_KEY, _record_with_malformed_entries())
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.unreadable_entries == 2
    assert bn.log.find("warn", "ignored at least 2 malformed entries")
    stored = json.loads(bv.metadata_store[adapter.STATE_KEY])["applied"]
    assert all(value in stored for value in _MALFORMED)
    # Demangle Symbol Here keeps them as well.
    adapter.demangle_symbol_at(bv, 0x1010, Options(add_comments=True))
    stored = json.loads(bv.metadata_store[adapter.STATE_KEY])["applied"]
    assert all(value in stored for value in _MALFORMED)


def test_revert_keeps_malformed_entries_it_cannot_revert(bn):
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    bv.store_metadata(adapter.STATE_KEY, _record_with_malformed_entries())
    adapter.demangle_symbols(bv, Options())
    summary = adapter.revert(bv)
    assert summary.restored == 2 and summary.unreadable_entries == 2
    assert all(sym.auto for sym in bv.get_symbols())
    # Only the malformed entries are left: nothing to revert, but nothing erased.
    assert json.loads(bv.metadata_store[adapter.STATE_KEY])["applied"] == _MALFORMED
    assert not adapter.has_state(bv)
    assert adapter.load_state(bv) == ([], {})
    # The next command keeps them again.
    adapter.demangle_symbols(bv, Options())
    stored = json.loads(bv.metadata_store[adapter.STATE_KEY])["applied"]
    assert all(value in stored for value in _MALFORMED) and adapter.has_state(bv)


def test_kept_malformed_entries_count_towards_the_record_limit(bn, monkeypatch):
    from legacy_demangler.core import state
    from legacy_demangler.core.errors import StateError

    monkeypatch.setattr(state, "MAX_ENTRIES", 3)
    bv = _view(bn, ["bar__3fooFi", "foo__Fi"])
    record = _record_with_malformed_entries()
    bv.store_metadata(adapter.STATE_KEY, record)
    with pytest.raises(StateError, match="too many renamed symbols"):
        adapter.demangle_symbols(bv, Options())
    assert bv.symbol_calls == [] and bv.metadata_store[adapter.STATE_KEY] == record


# ------------------------------------------------------- menu check cost


def test_has_state_never_reads_the_record_when_the_count_is_stored(bn):
    bv = _view(bn, ["bar__3fooFi"])
    adapter.demangle_symbols(bv, Options())
    assert bv.metadata_store[adapter.STATE_COUNT_KEY] == 1
    reads = []
    real = bv.query_metadata

    def query(key):
        reads.append(key)
        return real(key)

    bv.query_metadata = query
    assert adapter.has_state(bv) is True
    assert reads == [adapter.STATE_COUNT_KEY]
    bv.query_metadata = real
    adapter.revert(bv)
    assert adapter.STATE_COUNT_KEY not in bv.metadata_store and adapter.STATE_KEY not in bv.metadata_store
    assert not adapter.has_state(bv)


def test_undo_restores_the_record_and_its_count_together(bn):
    bv = _view(bn, ["bar__3fooFi"])
    adapter.demangle_symbols(bv, Options())
    adapter.revert(bv)
    assert not adapter.has_state(bv)
    bv.undo()
    assert adapter.has_state(bv)


@pytest.mark.parametrize("count", [True, -1, "1", 1.0, None])
def test_an_invalid_count_falls_back_to_reading_the_record(bn, count):
    bv = _view(bn, ["bar__3fooFi"])
    adapter.demangle_symbols(bv, Options())
    if count is None:
        bv.remove_metadata(adapter.STATE_COUNT_KEY)
    else:
        bv.store_metadata(adapter.STATE_COUNT_KEY, count)
    assert adapter.has_state(bv) is True


# ------------------------------------------------------- symbol limit


def test_the_symbol_limit_is_reported_not_only_logged(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SYMBOLS", 2)
    bv = _view(bn, ["bar__3fooFi", "foo__Fi", "baz__Fi"])
    markdown, plain, count = adapter.collect_report(bv, Options())
    assert count == 2
    for text in (markdown, plain):
        assert "Only the first 2 symbols of the view were examined." in text and "At least 2" in text
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.truncated and summary.renamed == 2
    assert bn.log.find("warn", "only the first 2 are examined")
    monkeypatch.setattr(adapter, "MAX_SYMBOLS", 10)
    assert not adapter.demangle_symbols(bv, Options()).truncated
    markdown, plain, _ = adapter.collect_report(bv, Options())
    assert "Only the first" not in markdown and "Only the first" not in plain
