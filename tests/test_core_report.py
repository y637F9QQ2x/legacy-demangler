"""Report rendering."""

from __future__ import annotations

import legacy_demangler.core.report as report
from legacy_demangler.core.detector import candidates
from legacy_demangler.core.codewarrior import parse_codewarrior
from legacy_demangler.core.report import ReportRow, render_candidates, render_markdown, render_text


def _rows():
    return [
        ReportRow(0x401000, parse_codewarrior("__or__3fooFR3foo")),
        ReportRow(None, parse_codewarrior("foo__Fi")),
    ]


def test_markdown_table_escapes_pipes():
    text = render_markdown("Report", _rows())
    assert text.startswith("# Report\n")
    assert "2 mangled symbols." in text
    assert "| Address | Scheme | Mangled | Demangled |" in text
    # Addresses are links that navigate in a report opened for the view.
    assert "| [0x401000](binaryninja://?expr=0x401000) | CodeWarrior | `__or__3fooFR3foo` | `foo::operator\\|(foo&)` |" in text
    assert "| - | CodeWarrior | `foo__Fi` | `foo(int)` |" in text
    plain = render_markdown("Report", _rows(), links=False)
    assert "| 0x401000 | CodeWarrior | `__or__3fooFR3foo` |" in plain


def test_markdown_handles_backticks():
    assert report._code("a`b") == "`` a`b ``"
    assert report._code("plain") == "`plain`"


def test_empty_reports():
    assert "No mangled names were found." in render_markdown("Report", [])
    assert "No mangled names were found." in render_text("Report", [])


def test_text_report():
    text = render_text("Report", _rows())
    assert text.splitlines()[:2] == ["Report", "======"]
    assert "0x401000  [CodeWarrior]  __or__3fooFR3foo" in text
    assert "    foo::operator|(foo&)" in text
    assert "1 mangled symbol." in render_text("R", _rows()[:1])


def test_truncation(monkeypatch):
    monkeypatch.setattr(report, "MAX_REPORT_ROWS", 1)
    rows = _rows()
    markdown = render_markdown("Report", rows, total=5)
    assert "5 mangled symbols." in markdown and "Only the first 1 are listed." in markdown
    assert markdown.count("CodeWarrior") == 1
    text = render_text("Report", rows, total=5)
    assert "Only the first 1 are listed." in text


def test_candidates_rendering():
    found = candidates("@note@raise$qv")
    markdown = render_candidates("@note@raise$qv", found)
    assert "## Borland C++ (chosen)" in markdown
    assert "## Delphi\n" in markdown
    assert "- Full: `note::raise()`" in markdown
    plain = render_candidates("@note@raise$qv", found, markdown=False)
    assert plain.splitlines() == ["Input: @note@raise$qv", "Borland C++ (chosen): note::raise()", "Delphi: note.raise(); cdecl"]
    assert "not mangled" in render_candidates("main", [])
    assert "not mangled" in render_candidates("main", [], markdown=False)


def test_status_columns_and_counts():
    rows = [
        ReportRow(0x1000, parse_codewarrior("bar__3fooFi"), "bar__3fooFi", report.STATUS_RENAME),
        ReportRow(0x1010, parse_codewarrior("get__2T1"), "T1::get", report.STATUS_CURRENT),
        ReportRow(0x1020, parse_codewarrior("__dt__3fooFv"), "my_dtor", report.STATUS_USER),
        ReportRow(0x1030, parse_codewarrior("__ct__3fooFi"), "", report.STATUS_RENAME),
        ReportRow(0x1040, parse_codewarrior("__ct__3fooFi"), "x", "custom status"),
    ]
    markdown = render_markdown("Report", rows)
    assert "5 mangled symbols: 2 will be renamed, 1 already demangled this way, 1 named by the user, skipped, 1 custom status." in markdown
    assert "| Address | Scheme | Mangled | Demangled | Current name | Status |" in markdown
    assert "| `T1::get` | already demangled this way |" in markdown
    assert "| `foo::foo(int)` | - | will be renamed |" in markdown
    text = render_text("Report", rows)
    assert "    (current name my_dtor; named by the user, skipped)" in text
    assert "    (will be renamed)" in text


def test_candidates_basis():
    found = candidates("foo__Fi")
    assert "## CodeWarrior (chosen for this binary)" in render_candidates("foo__Fi", found, basis="for this binary")
    plain = render_candidates("foo__Fi", found, markdown=False, basis="by default")
    assert plain.splitlines()[1] == "CodeWarrior (chosen by default): foo(int)"
    assert render_candidates("foo__Fi", found).startswith("# Look Up Mangled Name\n")


def test_types_and_comments_the_command_would_apply():
    rows = [
        ReportRow(0x1000, parse_codewarrior("foo<i>__Fi_v"), "foo<i>__Fi_v", report.STATUS_RENAME, "void (int32_t)", True),
        ReportRow(0x1010, parse_codewarrior("get__2T1Fv"), "T1::get()", report.STATUS_CURRENT, "", True),
        ReportRow(0x1020, parse_codewarrior("bar__3fooFi"), "bar__3fooFi", report.STATUS_RENAME),
    ]
    markdown = render_markdown("Report", rows)
    assert (
        "3 mangled symbols: 2 will be renamed, 1 already demangled this way. "
        "1 type would be applied. 2 signature comments would be added." in markdown
    )
    assert "| Current name | Status | Type to apply |" in markdown
    assert "| will be renamed | `void (int32_t)` |" in markdown
    assert "| already demangled this way | - |" in markdown
    text = render_text("Report", rows)
    assert "    type to apply: void (int32_t)" in text
    assert text.count("    adds the signature comment") == 2
    # Without types the column is left out; one of each is singular.
    single = render_markdown("Report", [ReportRow(0x1000, parse_codewarrior("bar__3fooFi"), "x", report.STATUS_RENAME, "t")])
    assert "1 mangled symbol: 1 will be renamed. 1 type would be applied." in single
    assert "Type to apply" not in render_markdown("Report", rows[1:])


# ------------------------------------------------------------- size caps


def test_long_cells_and_large_reports_are_capped():
    from legacy_demangler.core.model import Demangled

    result = Demangled("borland", "@f$qi", "f(" + "x" * 60000 + ")", "f")
    rows = [ReportRow(0x1000 + index, result, "@f$qi", report.STATUS_RENAME, "t" * 5000) for index in range(20000)]
    limit = report.MAX_REPORT_BYTES + 64 * 1024
    markdown = render_markdown("Report", rows)
    text = render_text("Report", rows)
    for rendered in (markdown, text):
        assert len(rendered) < limit
        assert "..." in rendered
        assert "Only the first " in rendered
    listed = int(markdown.split("Only the first ", 1)[1].split(" ", 1)[0])
    assert 0 < listed < 20000 and markdown.count("| Borland C++ |") == listed
    for rendered in (markdown, text):
        assert "t" * report.MAX_CELL_LENGTH + "..." in rendered
        assert "t" * (report.MAX_CELL_LENGTH + 1) not in rendered and "x" * report.MAX_CELL_LENGTH not in rendered


def test_short_rows_are_not_clipped():
    rows = _rows()
    assert "..." not in render_markdown("Report", rows) and "..." not in render_text("Report", rows)
    assert "Only the first" not in render_markdown("Report", rows)


# ---------------------------------------------------------- code-span safety


def _longest_backtick_run(text: str) -> int:
    longest = count = 0
    for char in text:
        count = count + 1 if char == "`" else 0
        longest = max(longest, count)
    return longest


def _spans_are_closed(cell: str) -> None:
    """The fence is longer than every backtick run inside, so the content cannot close the span."""
    fence = len(cell) - len(cell.lstrip("`"))
    assert fence and cell.endswith("`" * fence)
    assert fence > _longest_backtick_run(cell[fence : len(cell) - fence])


def test_backticks_never_close_a_code_span_early():
    for text in ("a``[click](http://e/x)``__Fv", "x```y", "`", "``", "a`b", "``lead", "trail``"):
        cell = report._code(text)
        _spans_are_closed(cell)
        assert text in cell  # no pipes here, so nothing is escaped
    found = candidates("a``[click](http://e/x)``__Fv")
    assert found  # the CodeWarrior parser accepts the name
    markdown = render_markdown("Report", [ReportRow(0x1000, result) for result in found])
    for line in markdown.splitlines():
        if not line.startswith("| [0x1000]"):
            continue
        # Outside the code spans nothing but the table structure remains: no live link.
        outside = line
        for result in found:
            for value in (result.mangled, result.full):
                outside = outside.replace(report._code(value), "")
        assert "](" not in outside.replace("[0x1000](binaryninja://?expr=0x1000)", "")


def test_a_preview_of_part_of_the_view_says_so_and_counts_at_least():
    rows = [ReportRow(0x1000, parse_codewarrior("foo__Fi"), "foo__Fi", report.STATUS_RENAME)]
    for text in (
        render_markdown("T", rows, examined_limit=5_000_000),
        render_text("T", rows, examined_limit=5_000_000),
    ):
        assert "Only the first 5,000,000 symbols of the view were examined." in text
        assert "At least 1 mangled symbol" in text
    for text in (render_markdown("T", [], examined_limit=10), render_text("T", [], examined_limit=10)):
        assert "first 10 symbols" in text
    for text in (render_markdown("T", rows), render_text("T", rows)):
        assert "Only the first" not in text and "At least" not in text
