"""Binary Ninja registration for Legacy Demangler: settings, commands, automatic demangler."""

from __future__ import annotations

import functools
import json
import threading
import traceback
from typing import Any, Callable, List, Optional, Tuple

import binaryninja as bn

from . import bn_adapter as adapter
from .core.errors import Cancelled, DemangleError
from .core.model import BORLAND, DELPHI, SCHEME_TITLES
from .core.options import AUTO, GROUP, GROUP_TITLE, SETTINGS, Options

__all__ = ["command_table", "register"]

TITLE = "Legacy Demangler"
MENU = "Legacy Demangler\\"

DEMANGLE_ALL = "Demangle All Symbols"
DEMANGLE_HERE = "Demangle Symbol Here"
LOOK_UP = "Look Up Mangled Name..."
LOOK_UP_HERE = "Look Up Mangled Name Here"
PREVIEW = "List Mangled Symbols (Preview)"
REVERT = "Revert Demangled Names"

_REGISTERED = False
_DEMANGLER: Optional[type] = None


class _Dismissed(Exception):
    """The user dismissed a prompt."""


class _Busy(Exception):
    """Another Legacy Demangler operation is running on the same file."""


# --------------------------------------------------------------------- helpers


def _ui_enabled() -> bool:
    try:
        return bool(bn.core_ui_enabled())
    except Exception:
        return False


def _message(bv: Any, title: str, text: str, *, error: bool = False) -> None:
    logger = adapter.get_logger(bv)
    if error:
        logger.log_error(text)
    else:
        logger.log_info(text)
    if _ui_enabled():
        icon = bn.MessageBoxIcon.ErrorIcon if error else bn.MessageBoxIcon.InformationIcon
        bn.show_message_box(title, text, bn.MessageBoxButtonSet.OKButtonSet, icon)


def _report(bv: Any, title: str, markdown: str, plain: str) -> None:
    """A Markdown report tied to the view (links navigate) when possible; the log without a UI."""
    if not _ui_enabled():
        adapter.get_logger(bv).log_info(plain.rstrip())
        return
    show = getattr(bv, "show_markdown_report", None)
    if callable(show):
        try:
            show(title, markdown, plain)
            return
        except Exception:
            pass
    bn.show_markdown_report(title, markdown, plain)


def _on_main_thread(func: Callable[[], None]) -> None:
    runner = getattr(bn, "execute_on_main_thread", None)
    if _ui_enabled() and callable(runner):
        runner(func)
    else:
        func()


def _plural(count: int, word: str, suffix: str = "s") -> str:
    return f"{count:,} {word}{'' if count == 1 else suffix}"


def _command(title: str) -> Callable[[Callable[..., None]], Callable[..., None]]:
    """Wrap a command: dismissed prompts are silent, errors are logged and shown."""

    def decorate(func: Callable[..., None]) -> Callable[..., None]:
        @functools.wraps(func)
        def wrapper(bv: Any, *args: Any) -> None:
            try:
                func(bv, *args)
            except _Dismissed:
                return
            except _Busy:
                _message(
                    bv,
                    title,
                    "Another Legacy Demangler operation is still running on this file. "
                    "Try again when it has finished.",
                    error=True,
                )
            except DemangleError as exc:
                _message(bv, title, f"{title}: {exc}", error=True)
            except Exception as exc:
                adapter.get_logger(bv).log_error(f"{title} failed:\n{traceback.format_exc()}")
                _message(bv, title, f"{title} failed unexpectedly: {exc}", error=True)

        return wrapper

    return decorate


def _guard(predicate: Callable[..., bool]) -> Callable[..., bool]:
    """``is_valid`` callbacks must never raise."""

    @functools.wraps(predicate)
    def wrapper(*args: Any) -> bool:
        try:
            return bool(predicate(*args))
        except Exception:
            return False

    return wrapper


def _acquire(bv: Any) -> threading.Lock:
    lock = adapter.session_lock(bv)
    if not lock.acquire(blocking=False):
        raise _Busy()
    return lock


def _styles(summary: adapter.ApplySummary, options: Options) -> List[str]:
    """Sentences that explain how the binary's ambiguous names were written."""
    out = []
    schemes = set(summary.by_scheme)
    borland = summary.preferences.get("borland")
    if borland and schemes & {BORLAND, DELPHI}:
        style = "Delphi paths" if borland == DELPHI else "C++ signatures"
        basis = "chosen by the Borland Name Style setting" if options.borland_style != AUTO else "chosen from this binary's names"
        out.append(f"Borland-mangled names are written as {style} ({basis}).")
    return out


def _annotation_text(summary: Any) -> str:
    """`` Applied N types. Added N comments.`` (empty when neither happened)."""
    text = ""
    if summary.types:
        text += f" Applied {_plural(summary.types, 'type')}."
    if summary.comments:
        text += f" Added {_plural(summary.comments, 'comment')}."
    return text


def _caveats(summary: Any) -> str:
    """Sentences about data the command could not examine or read (empty when none)."""
    text = ""
    if getattr(summary, "truncated", False):
        text += (
            f" Only the first {adapter.MAX_SYMBOLS:,} symbols of the view were examined, "
            "so more mangled names may remain."
        )
    unreadable = getattr(summary, "unreadable_entries", 0)
    if unreadable:
        entries = "malformed entry" if unreadable == 1 else "malformed entries"
        text += (
            f" Ignored at least {unreadable:,} {entries} of the stored record "
            "(kept in it, but they cannot be reverted)."
        )
    return text


def _summary_text(summary: adapter.ApplySummary, options: Optional[Options] = None) -> str:
    return _summary_body(summary, options) + _caveats(summary)


def _summary_body(summary: adapter.ApplySummary, options: Optional[Options] = None) -> str:
    options = options or Options()
    if not summary.schemes_enabled:
        return (
            "All schemes are turned off (Settings > Legacy Demangler > Enable ...), so no names were demangled."
        )
    skipped = []
    if summary.skipped_user:
        skipped.append(f"{_plural(summary.skipped_user, 'mangled name')} named by the user")
    if summary.skipped_other:
        skipped.append(
            f"{_plural(summary.skipped_other, 'mangled name')} that came from another source "
            "(debug information or another demangler)"
        )
    skipped_text = f" Skipped {' and '.join(skipped)}." if skipped else ""
    annotations = _annotation_text(summary)
    if not summary.renamed:
        if summary.unchanged:
            text = (
                f"Examined {_plural(summary.examined, 'symbol')}; "
                f"{_plural(summary.unchanged, 'mangled name')} {'is' if summary.unchanged == 1 else 'are'} "
                "already demangled this way, so nothing was renamed."
            )
            if annotations:
                text += annotations + " Use Undo or Revert Demangled Names to remove them."
        elif skipped:
            text = f"Examined {_plural(summary.examined, 'symbol')}; nothing was renamed."
        else:
            text = (
                f"Examined {_plural(summary.examined, 'symbol')}; none has a Borland, Delphi or "
                "CodeWarrior mangled name in an enabled scheme."
            )
        return text + skipped_text
    parts = [
        f"{count:,} {SCHEME_TITLES.get(scheme, scheme)}" for scheme, count in sorted(summary.by_scheme.items())
    ]
    text = f"Renamed {_plural(summary.renamed, 'symbol')} ({', '.join(parts)})."
    if summary.replaced_automatic:
        text += (
            f" {_plural(summary.replaced_automatic, 'name')} from automatic demangling "
            f"{'was' if summary.replaced_automatic == 1 else 'were'} made consistent with the rest of the binary."
        )
    text += annotations
    if summary.unchanged:
        text += f" {_plural(summary.unchanged, 'name')} already matched."
    text += skipped_text
    styles = _styles(summary, options)
    if styles:
        text += " " + " ".join(styles)
    return text + " Use Undo or Revert Demangled Names to restore the previous names."


# -------------------------------------------------------------- background tasks


class _Task(bn.BackgroundTaskThread):
    """Runs ``work(task)`` off the UI thread and releases the file's lock afterwards."""

    def __init__(
        self, bv: Any, title: str, work: Callable[["_Task"], None], lock: threading.Lock, cancelled_text: str
    ) -> None:
        super().__init__(f"{TITLE}: {title}", True)
        self.bv = bv
        self.title = title
        self.work = work
        self.cancelled_text = cancelled_text
        self._lock = lock
        self._released = False
        self._release_guard = threading.Lock()

    def release(self) -> None:
        with self._release_guard:
            if self._released:
                return
            self._released = True
        self._lock.release()

    def set_progress(self, text: str) -> None:
        self.progress = text

    def is_cancelled(self) -> bool:
        return bool(self.cancelled)

    def run(self) -> None:
        try:
            self.work(self)
        except Cancelled:
            adapter.get_logger(self.bv).log_info(f"{self.title} cancelled; {self.cancelled_text}")
        except DemangleError as exc:
            # An anticipated condition (as in the synchronous command wrapper): no traceback.
            expected = f"{self.title}: {exc}"
            _on_main_thread(lambda: _message(self.bv, self.title, expected, error=True))
        except Exception as exc:
            adapter.get_logger(self.bv).log_error(f"{self.title} failed:\n{traceback.format_exc()}")
            text = f"{self.title} failed unexpectedly: {exc}"
            _on_main_thread(lambda: _message(self.bv, self.title, text, error=True))
        finally:
            self.release()


def _start(
    bv: Any, title: str, work: Callable[[_Task], None], cancelled_text: str, exclusive: bool = True
) -> _Task:
    """Run ``work`` in a background task; ``exclusive`` tasks hold the file's lock (they may change it)."""
    if exclusive:
        lock = _acquire(bv)
    else:
        lock = threading.Lock()
        lock.acquire()
    task: Optional[_Task] = None
    try:
        task = _Task(bv, title, work, lock, cancelled_text)
        task.start()
    except BaseException:
        if task is None:
            lock.release()
        else:
            task.release()
        raise
    return task


# ---------------------------------------------------------------------- commands


@_command(DEMANGLE_ALL)
def demangle_symbols(bv: Any) -> None:
    options = adapter.options_for_view(bv)

    def work(task: _Task) -> None:
        summary = adapter.demangle_symbols(bv, options, task.set_progress, task.is_cancelled)
        text = _summary_text(summary, options)
        _on_main_thread(lambda: _message(bv, DEMANGLE_ALL, text))

    _start(bv, DEMANGLE_ALL, work, "no names were changed (the renames made so far were rolled back).")


def _here_outcome(bv: Any, address: int, outcome: adapter.HereResult) -> None:
    """Log (and, when nothing was done, show) what Demangle Symbol Here did."""
    logger = adapter.get_logger(bv)
    for sym, result in outcome.renamed:
        logger.log_info(f"{sym.address:#x}: {result.full} [{result.title}]")
    for sym, result in outcome.annotated:
        logger.log_info(f"{sym.address:#x}: {result.full} [{result.title}] (already named; comment or type added)")
    if outcome.renamed or outcome.annotated:
        for raw, reason in outcome.skipped:
            logger.log_info(f"{address:#x}: skipped {raw} because {reason}")
        return
    if outcome.skipped:
        reasons = "; ".join(f"{raw} was skipped because {reason}" for raw, reason in outcome.skipped)
        _message(bv, DEMANGLE_HERE, f"Nothing to rename at {address:#x}: {reasons}.")
    else:
        _message(
            bv,
            DEMANGLE_HERE,
            f"No symbol with a legacy mangled name is defined at or referenced from {address:#x}.",
        )


@_command(DEMANGLE_HERE)
def demangle_symbol_here(bv: Any, address: int) -> None:
    options = adapter.options_for_view(bv)

    def work(task: _Task) -> None:
        # Reads all of the binary's names first (to resolve ambiguous names
        # the way Demangle All Symbols would), hence a background task.
        outcome = adapter.demangle_symbol_at(bv, address, options, task.set_progress, task.is_cancelled)
        _on_main_thread(lambda: _here_outcome(bv, address, outcome))

    _start(bv, DEMANGLE_HERE, work, "nothing was changed.")


def _show_lookup(bv: Any, text: str, title: str) -> None:
    """Show the interpretations of ``text``, chosen with the binary's names (read in the background)."""

    def work(task: _Task) -> None:
        markdown, plain, _ = adapter.describe_name(text, bv=bv, progress=task.set_progress, is_cancelled=task.is_cancelled)
        _on_main_thread(lambda: _report(bv, "Look Up Mangled Name", markdown, plain))

    if getattr(bv, "file", None) is None:
        markdown, plain, _ = adapter.describe_name(text)
        _report(bv, "Look Up Mangled Name", markdown, plain)
        return
    _start(bv, title, work, "nothing was shown.", exclusive=False)


@_command(LOOK_UP)
def demangle_name(bv: Any) -> None:
    value = bn.get_text_line_input("Mangled name:", "Legacy Demangler: Look Up Mangled Name")
    if value is None:
        raise _Dismissed()
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="replace")
    text = str(value).strip()
    if not text:
        raise _Dismissed()
    _show_lookup(bv, text, LOOK_UP)


@_command(LOOK_UP_HERE)
def demangle_name_here(bv: Any, address: int) -> None:
    raw = adapter.mangled_name_at(bv, address)
    if raw is None:
        _message(bv, LOOK_UP_HERE, f"No symbol with a legacy mangled name is defined at or referenced from {address:#x}.")
        return
    _show_lookup(bv, raw, LOOK_UP_HERE)


@_command(PREVIEW)
def show_report(bv: Any) -> None:
    options = adapter.options_for_view(bv)

    def work(task: _Task) -> None:
        markdown, plain, _ = adapter.collect_report(bv, options, task.set_progress, task.is_cancelled)
        _on_main_thread(lambda: _report(bv, "Legacy Demangler: Mangled Symbols", markdown, plain))

    _start(bv, PREVIEW, work, "nothing was changed.")


@_command(REVERT)
def revert_names(bv: Any) -> None:
    def work(task: _Task) -> None:
        # Up to MAX_ENTRIES recorded names: off the UI thread, cancellable (one undo step).
        summary = adapter.revert(bv, task.set_progress, task.is_cancelled)
        text = _revert_text(summary)
        _on_main_thread(lambda: _message(bv, REVERT, text))

    _start(bv, REVERT, work, "nothing was changed.")


def _revert_text(summary: adapter.RevertSummary) -> str:
    """What Revert Demangled Names did, for the message box."""
    parts = []
    if summary.restored or summary.changed_since or not (summary.comments or summary.types_removed or summary.types_kept):
        parts.append(f"Restored {_plural(summary.restored, 'original name')}.")
    text = " ".join(parts)
    if summary.changed_since:
        text += f" {_plural(summary.changed_since, 'symbol')} renamed since then kept their current names."
    if summary.comments:
        text += f" Removed {_plural(summary.comments, 'comment')}."
    if summary.types_removed:
        text += f" Removed {_plural(summary.types_removed, 'variable type')}."
    if summary.types_kept:
        text += (
            f" {_plural(summary.types_kept, 'function prototype')} set by Legacy Demangler "
            f"{'was' if summary.types_kept == 1 else 'were'} kept: Binary Ninja cannot remove a user prototype "
            "(use Undo right after a command to discard them)."
        )
    text += _caveats(summary)
    return text.strip()


# ---------------------------------------------------------------------- validity


@_guard
def _has_state(bv: Any) -> bool:
    return adapter.has_state(bv)


@_guard
def _has_mangled_symbol_at(bv: Any, address: int) -> bool:
    return adapter.has_mangled_symbol_at(bv, address)


# ------------------------------------------------------------------ registration


def command_table() -> List[Tuple[str, str, str, Callable[..., None], Optional[Callable[..., bool]]]]:
    """``(kind, name, description, action, is_valid)`` for every command."""
    return [
        (
            "global",
            MENU + DEMANGLE_ALL,
            "Rename every symbol with a Borland, Delphi or CodeWarrior mangled name (one undo step)",
            demangle_symbols,
            None,
        ),
        (
            "address",
            MENU + DEMANGLE_HERE,
            "Rename the mangled symbol at this address or referenced by this instruction",
            demangle_symbol_here,
            _has_mangled_symbol_at,
        ),
        (
            "global",
            MENU + LOOK_UP,
            "Show how a mangled name demangles in each scheme (changes nothing)",
            demangle_name,
            None,
        ),
        (
            "address",
            MENU + LOOK_UP_HERE,
            "Show how the mangled name at this address demangles in each scheme (changes nothing)",
            demangle_name_here,
            _has_mangled_symbol_at,
        ),
        (
            "global",
            MENU + PREVIEW,
            "List every mangled symbol and what Demangle All Symbols would do with it (changes nothing)",
            show_report,
            None,
        ),
        (
            "global",
            MENU + REVERT,
            "Restore the names that Legacy Demangler commands replaced in this file",
            revert_names,
            _has_state,
        ),
    ]


def _register_settings() -> None:
    settings = bn.Settings()
    settings.register_group(GROUP, GROUP_TITLE)
    for key, properties in SETTINGS:
        # False for a key that already exists (the plugin installed twice) is not a problem.
        if not settings.register_setting(key, json.dumps(properties)) and not settings.contains(key):
            adapter.get_logger().log_warn(f"could not register setting {key}")


def _register_demangler() -> None:
    """Register the automatic demangler; it reads the settings while demangling."""
    global _DEMANGLER
    if not hasattr(bn, "Demangler"):
        adapter.get_logger().log_warn("this Binary Ninja version has no Demangler interface")
        return
    try:
        demangler = adapter.demangler_class()
        if demangler.register() is False:
            adapter.get_logger().log_warn("Binary Ninja rejected the automatic demangler")
            return
        _DEMANGLER = demangler
    except Exception:
        adapter.get_logger().log_error(f"could not register the automatic demangler:\n{traceback.format_exc()}")


def register() -> bool:
    """Register settings, commands and the automatic demangler once; later calls return False."""
    global _REGISTERED
    if _REGISTERED:
        return False
    _REGISTERED = True
    _register_settings()
    for kind, name, description, action, is_valid in command_table():
        if kind == "address":
            bn.PluginCommand.register_for_address(name, description, action, is_valid)
        else:
            bn.PluginCommand.register(name, description, action, is_valid)
    _register_demangler()
    return True
