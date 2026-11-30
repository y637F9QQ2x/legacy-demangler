"""Markdown and plain-text reports of demangled names."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Optional, Sequence

from .model import SCHEME_TITLES, Demangled

__all__ = [
    "MAX_REPORT_ROWS",
    "STATUSES",
    "STATUS_CURRENT",
    "STATUS_OTHER",
    "STATUS_REDEMANGLE",
    "STATUS_RENAME",
    "STATUS_USER",
    "ReportRow",
    "render_candidates",
    "render_markdown",
    "render_text",
]

MAX_REPORT_ROWS = 20000

#: What Demangle All Symbols would do with a symbol (the report's Status column).
STATUS_RENAME = "will be renamed"
STATUS_REDEMANGLE = "will be renamed (replaces the automatic name)"
STATUS_CURRENT = "already demangled this way"
STATUS_USER = "named by the user, skipped"
STATUS_OTHER = "named by another source, skipped"
STATUSES = (STATUS_RENAME, STATUS_REDEMANGLE, STATUS_CURRENT, STATUS_USER, STATUS_OTHER)


@dataclass(frozen=True)
class ReportRow:
    """One mangled symbol of a preview.

    ``status`` says what Demangle All Symbols would do with the name,
    ``type_text`` the prototype or variable type it would apply (empty: none)
    and ``comment`` whether it would add the signature comment.
    """

    address: Optional[int]
    result: Demangled
    current: str = ""
    status: str = ""
    type_text: str = ""
    comment: bool = False


def _code(text: str) -> str:
    """A Markdown code span that is safe inside a table cell (GFM escapes ``|`` as ``\\|``)."""
    text = text.replace("|", "\\|")
    fence = "``" if "`" in text else "`"
    pad = " " if "`" in text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _address(address: Optional[int]) -> str:
    return "-" if address is None else f"{address:#x}"


def _address_link(address: Optional[int]) -> str:
    """A link that navigates to ``address`` in Binary Ninja's report view."""
    if address is None:
        return "-"
    return f"[{address:#x}](binaryninja://?expr={address:#x})"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _summary(rows: Sequence[ReportRow], total: int) -> str:
    text = _plural(total, "mangled symbol")
    counts = Counter(row.status for row in rows if row.status)
    if counts:
        parts = [f"{counts[status]} {status}" for status in STATUSES if counts[status]]
        parts.extend(f"{count} {status}" for status, count in sorted(counts.items()) if status not in STATUSES)
        text += ": " + ", ".join(parts)
    text += "."
    types = sum(1 for row in rows if row.type_text)
    comments = sum(1 for row in rows if row.comment)
    if types:
        text += f" {_plural(types, 'type')} would be applied."
    if comments:
        text += f" {_plural(comments, 'signature comment')} would be added."
    return text


def render_markdown(title: str, rows: Sequence[ReportRow], total: Optional[int] = None, links: bool = True) -> str:
    """A table of ``rows``; ``total`` is the number of rows before truncation.

    With ``links`` addresses are ``binaryninja://?expr=`` links (clickable in
    a report opened for a view).
    """
    total = len(rows) if total is None else total
    lines = [f"# {title}", ""]
    if not rows:
        lines.append("No mangled names were found.")
        return "\n".join(lines) + "\n"
    shown = rows[:MAX_REPORT_ROWS]
    lines.append(_summary(rows, total))
    if total > len(shown):
        lines.append(f"Only the first {len(shown)} are listed.")
    with_status = any(row.status for row in shown)
    with_types = any(row.type_text for row in shown)
    header = "| Address | Scheme | Mangled | Demangled |"
    rule = "|---|---|---|---|"
    if with_status:
        header += " Current name | Status |"
        rule += "---|---|"
    if with_types:
        header += " Type to apply |"
        rule += "---|"
    lines.extend(["", header, rule])
    address = _address_link if links else _address
    for row in shown:
        result = row.result
        line = (
            f"| {address(row.address)} | {SCHEME_TITLES.get(result.scheme, result.scheme)} "
            f"| {_code(result.mangled)} | {_code(result.full)} |"
        )
        if with_status:
            line += f" {_code(row.current) if row.current else '-'} | {row.status or '-'} |"
        if with_types:
            line += f" {_code(row.type_text) if row.type_text else '-'} |"
        lines.append(line)
    return "\n".join(lines) + "\n"


def render_text(title: str, rows: Sequence[ReportRow], total: Optional[int] = None) -> str:
    """Plain-text version of :func:`render_markdown`."""
    total = len(rows) if total is None else total
    lines = [title, "=" * len(title)]
    if not rows:
        lines.append("No mangled names were found.")
        return "\n".join(lines) + "\n"
    shown = rows[:MAX_REPORT_ROWS]
    lines.append(_summary(rows, total))
    if total > len(shown):
        lines.append(f"Only the first {len(shown)} are listed.")
    for row in shown:
        result = row.result
        lines.append(f"{_address(row.address)}  [{SCHEME_TITLES.get(result.scheme, result.scheme)}]  {result.mangled}")
        lines.append(f"    {result.full}")
        if row.status:
            current = f"current name {row.current}; " if row.current else ""
            lines.append(f"    ({current}{row.status})")
        if row.type_text:
            lines.append(f"    type to apply: {row.type_text}")
        if row.comment:
            lines.append("    adds the signature comment")
    return "\n".join(lines) + "\n"


def render_candidates(name: str, results: Sequence[Demangled], markdown: bool = True, basis: Optional[str] = None) -> str:
    """Every interpretation of one name (for the interactive lookup command).

    The first result is the one the commands would use; ``basis`` says why
    (for example ``"for this binary"``) and is shown with the marker.
    """
    marker_text = " (chosen)" if basis is None else f" (chosen {basis})"
    title = "Look Up Mangled Name"
    if markdown:
        lines = [f"# {title}", "", f"Input: {_code(name)}", ""]
        if not results:
            lines.append("The name is not mangled in any enabled scheme.")
        for index, result in enumerate(results):
            marker = marker_text if index == 0 else ""
            lines.extend(
                [
                    f"## {result.title}{marker}",
                    "",
                    f"- Full: {_code(result.full)}",
                    f"- Name: {_code(result.name)}",
                    f"- Kind: {result.kind}",
                    "",
                ]
            )
        return "\n".join(lines).rstrip() + "\n"
    lines = [f"Input: {name}"]
    if not results:
        lines.append("The name is not mangled in any enabled scheme.")
    for index, result in enumerate(results):
        marker = marker_text if index == 0 else ""
        lines.append(f"{result.title}{marker}: {result.full}")
    return "\n".join(lines) + "\n"
