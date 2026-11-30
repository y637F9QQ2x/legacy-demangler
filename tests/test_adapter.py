"""Binary Ninja adapter, exercised against the fake API."""

from __future__ import annotations

import json

import pytest

from legacy_demangler import bn_adapter as adapter
from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, WATCOM
from legacy_demangler.core.options import KEY_ADD_COMMENTS, KEY_CFRONT_PREFERENCE, SCHEME_KEYS, SETTINGS, Options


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
    settings.set_bool(SCHEME_KEYS[WATCOM], False)
    settings.set_bool(KEY_ADD_COMMENTS, True)
    settings.set_string(KEY_CFRONT_PREFERENCE, GNU_V2)
    options = adapter.read_options()
    assert WATCOM not in options.schemes
    assert options.add_comments is True
    assert options.cfront_preference == GNU_V2


# -------------------------------------------------------- demangle symbols


def test_demangle_symbols_renames_and_records(bn):
    bv = _view(bn, ["bar__3fooi", "_$_3foo", "foo__Fi", "main", "@xmsg@raise$qv"])
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.examined == 5
    assert summary.renamed == 4
    assert summary.comments == 0
    assert summary.by_scheme == {GNU_V2: 3, BORLAND: 1}
    # gnu-only names vote, so the ambiguous foo__Fi follows GNU v2.
    assert summary.preferences["cfront"] == GNU_V2
    symbols = _by_raw(bv)
    assert symbols["bar__3fooi"].short_name == "foo::bar"
    assert symbols["bar__3fooi"].full_name == "foo::bar(int)"
    assert symbols["bar__3fooi"].auto is False
    assert symbols["_$_3foo"].short_name == "foo::~foo"
    assert symbols["@xmsg@raise$qv"].full_name == "xmsg::raise()"
    assert symbols["main"].short_name == "main" and symbols["main"].auto is True
    # One undo step, symbols modified in bulk.
    assert bv.events == [("transaction_begin", None), ("bulk_begin", None), ("bulk_end", None), ("transaction_commit", None)]
    assert len(bv.undo_stack) == 1
    assert adapter.has_state(bv)
    entries, preferences = adapter.load_state(bv)
    assert {entry.raw_name for entry in entries} == {"bar__3fooi", "_$_3foo", "foo__Fi", "@xmsg@raise$qv"}
    assert preferences["cfront"] == GNU_V2


def test_demangle_symbols_comments_only_where_empty(bn):
    bv = _view(bn, ["bar__3fooi", "foo__Fi"])
    bv.set_comment_at(0x1010, "keep me")
    summary = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert summary.comments == 1
    assert bv.get_comment_at(0x1000) == "foo::bar(int)"
    assert bv.get_comment_at(0x1010) == "keep me"


def test_demangle_symbols_respects_enabled_schemes(bn):
    bv = _view(bn, ["bar__3fooi", "@xmsg@raise$qv", "W?a$ni"])
    summary = adapter.demangle_symbols(bv, Options(schemes=(WATCOM,)))
    assert summary.by_scheme == {WATCOM: 1}
    symbols = _by_raw(bv)
    assert symbols["W?a$ni"].short_name == "a"
    assert symbols["bar__3fooi"].auto is True


def test_demangle_symbols_skips_user_and_already_demangled(bn):
    bv = _view(bn, [])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "bar__3fooi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1010, "foo", "foo(int)", "foo__Fi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.LocalLabelSymbol, 0x1020, "baz__3fooi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1030, "_Z3foov"))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 0
    assert bv.symbol_calls == [("define_user_symbol", bv.symbol_calls[0][1])]  # only the setup call
    assert not adapter.has_state(bv)


def test_demangle_symbols_keeps_iat_suffix(bn):
    bv = _view(bn, [])
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.ImportAddressSymbol, 0x1000, "bar__3fooi@IAT", "bar__3fooi@IAT", "bar__3fooi"))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.renamed == 1
    sym = _by_raw(bv)["bar__3fooi"]
    assert sym.short_name == "foo::bar@IAT"
    assert sym.full_name == "foo::bar(int)@IAT"
    assert sym.type == bn.SymbolType.ImportAddressSymbol


def test_demangle_symbols_cancel_rolls_back(bn):
    bv = _view(bn, ["bar__3fooi", "foo__Fi"])
    with pytest.raises(Cancelled):
        adapter.demangle_symbols(bv, Options(), is_cancelled=lambda: True)
    assert all(sym.auto for sym in bv.get_symbols())
    assert not adapter.has_state(bv)


def test_demangle_symbols_reports_progress(bn):
    bv = _view(bn, ["bar__3fooi"])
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
    assert result.scheme == CODEWARRIOR  # the default preference, no recorded votes
    assert _by_raw(bv)["foo__Fi"].full_name == "foo(int)"
    # Still offered (to explain), but nothing is left to do.
    assert adapter.has_mangled_symbol_at(bv, 0x1010, Options())
    again = adapter.demangle_symbol_at(bv, 0x1010, Options())
    assert again.renamed == [] and again.skipped == [("foo__Fi", "it is already demangled this way")]
    assert len(adapter.load_state(bv)[0]) == 1


def test_demangle_symbol_at_uses_recorded_preferences(bn):
    bv = _view(bn, ["bar__3fooi", "get__2T1"])
    adapter.demangle_symbols(bv, Options(schemes=(GNU_V2,)))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "get__2T2"))
    _, result = adapter.demangle_symbol_at(bv, 0x1100, Options()).renamed[0]
    assert result.scheme == GNU_V2
    assert result.full == "T2::get(void)"


# ------------------------------------------------------------------ revert


def test_revert_restores_names_and_comments(bn):
    bv = _view(bn, ["bar__3fooi", "foo__Fi", "@xmsg@raise$qv"])
    adapter.demangle_symbols(bv, Options(add_comments=True))
    bv.set_comment_at(0x1010, "edited by the user")
    summary = adapter.revert(bv)
    assert (summary.restored, summary.changed_since, summary.comments) == (3, 0, 2)
    assert all(sym.auto and sym.short_name == sym.raw_name for sym in bv.get_symbols())
    assert bv.get_comment_at(0x1000) == ""
    assert bv.get_comment_at(0x1010) == "edited by the user"
    assert not adapter.has_state(bv)


def test_revert_keeps_names_changed_since(bn):
    bv = _view(bn, ["bar__3fooi", "foo__Fi"])
    adapter.demangle_symbols(bv, Options())
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "my_name", "my_name", "bar__3fooi"))
    summary = adapter.revert(bv)
    assert (summary.restored, summary.changed_since) == (1, 1)
    assert _by_raw(bv)["bar__3fooi"].short_name == "my_name"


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
    bv = _view(bn, ["bar__3fooi", "main", "@xmsg@raise$qv"])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "W?a$ni"))
    markdown, plain, count = adapter.collect_report(bv, Options())
    assert count == 3
    assert "foo::bar(int)" in plain and "xmsg::raise()" in plain and "int __near a" in plain
    assert "main" not in plain.replace("Legacy Demangler", "")
    assert markdown.startswith("# Legacy Demangler: Mangled Symbols\n")
    assert (
        "| [0x1000](binaryninja://?expr=0x1000) | GNU v2 | `bar__3fooi` | `foo::bar(int)` | `bar__3fooi` | will be renamed |"
        in markdown
    )
    assert "| `W?a$ni` | named by the user, skipped |" in markdown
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

    result = demangle_one("bar__3fooi", Options(schemes=(GNU_V2,)))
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
    result = bn.demangle_any("bar__3fooi")
    assert result.name.name == ["foo", "bar(int)"]
    demangler = bn.Demangler._registered_demanglers[-1]
    assert demangler.is_mangled_string("W?a$ni")
    assert not demangler.is_mangled_string(None)
    assert not demangler.is_mangled_string("x" * 20000)
    assert demangler.demangle(12345) is None


def test_demangler_class_without_parameters(bn):
    cls = adapter.demangler_class(Options(automatic_parameters=False, schemes=(GNU_V2,)))
    cls.register()
    assert bn.demangle_any("bar__3fooi").name.name == ["foo", "bar"]
    assert bn.demangle_any("@xmsg@raise$qv") is None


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
