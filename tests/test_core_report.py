"""Report rendering."""

from __future__ import annotations

import legacy_demangler.core.report as report
from legacy_demangler.core.detector import candidates
from legacy_demangler.core.gnu_v2 import parse_gnu_v2
from legacy_demangler.core.report import ReportRow, render_candidates, render_markdown, render_text


def _rows():
    return [
        ReportRow(0x401000, parse_gnu_v2("__or__3fooRT0")),
        ReportRow(None, parse_gnu_v2("foo__Fi")),
    ]


def test_markdown_table_escapes_pipes():
    text = render_markdown("Report", _rows())
    assert text.startswith("# Report\n")
    assert "2 mangled symbols." in text
    assert "| Address | Scheme | Mangled | Demangled |" in text
    # Addresses are links that navigate in a report opened for the view.
    assert "| [0x401000](binaryninja://?expr=0x401000) | GNU v2 | `__or__3fooRT0` | `foo::operator\\|(foo &)` |" in text
    assert "| - | GNU v2 | `foo__Fi` | `foo(int)` |" in text
    plain = render_markdown("Report", _rows(), links=False)
    assert "| 0x401000 | GNU v2 | `__or__3fooRT0` |" in plain


def test_markdown_handles_backticks():
    assert report._code("a`b") == "`` a`b ``"
    assert report._code("plain") == "`plain`"


def test_empty_reports():
    assert "No mangled names were found." in render_markdown("Report", [])
    assert "No mangled names were found." in render_text("Report", [])


def test_text_report():
    text = render_text("Report", _rows())
    assert text.splitlines()[:2] == ["Report", "======"]
    assert "0x401000  [GNU v2]  __or__3fooRT0" in text
    assert "    foo::operator|(foo &)" in text
    assert "1 mangled symbol." in render_text("R", _rows()[:1])


def test_truncation(monkeypatch):
    monkeypatch.setattr(report, "MAX_REPORT_ROWS", 1)
    rows = _rows()
    markdown = render_markdown("Report", rows, total=5)
    assert "5 mangled symbols." in markdown and "Only the first 1 are listed." in markdown
    assert markdown.count("GNU v2") == 1
    text = render_text("Report", rows, total=5)
    assert "Only the first 1 are listed." in text


def test_candidates_rendering():
    found = candidates("foo__Fi")
    markdown = render_candidates("foo__Fi", found)
    assert "## CodeWarrior (chosen)" in markdown
    assert "## GNU v2\n" in markdown
    assert "- Full: `foo(int)`" in markdown
    plain = render_candidates("foo__Fi", found, markdown=False)
    assert plain.splitlines() == ["Input: foo__Fi", "CodeWarrior (chosen): foo(int)", "GNU v2: foo(int)"]
    assert "not mangled" in render_candidates("main", [])
    assert "not mangled" in render_candidates("main", [], markdown=False)


def test_status_columns_and_counts():
    rows = [
        ReportRow(0x1000, parse_gnu_v2("bar__3fooi"), "bar__3fooi", report.STATUS_RENAME),
        ReportRow(0x1010, parse_gnu_v2("get__2T1"), "T1::get", report.STATUS_CURRENT),
        ReportRow(0x1020, parse_gnu_v2("_$_3foo"), "my_dtor", report.STATUS_USER),
        ReportRow(0x1030, parse_gnu_v2("__3fooi"), "", report.STATUS_RENAME),
        ReportRow(0x1040, parse_gnu_v2("__3fooi"), "x", "custom status"),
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
        ReportRow(0x1000, parse_gnu_v2("foo__H1Zi_X01_v"), "foo__H1Zi_X01_v", report.STATUS_RENAME, "void (int32_t)", True),
        ReportRow(0x1010, parse_gnu_v2("get__2T1"), "T1::get(void)", report.STATUS_CURRENT, "", True),
        ReportRow(0x1020, parse_gnu_v2("bar__3fooi"), "bar__3fooi", report.STATUS_RENAME),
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
    single = render_markdown("Report", [ReportRow(0x1000, parse_gnu_v2("bar__3fooi"), "x", report.STATUS_RENAME, "t")])
    assert "1 mangled symbol: 1 will be renamed. 1 type would be applied." in single
    assert "Type to apply" not in render_markdown("Report", rows[1:])
