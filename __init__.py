"""Binary Ninja entry point for Legacy Demangler.

Binary Ninja imports this folder as a package under a name it chooses, so every
import below is relative.
"""

# Only the absence of Binary Ninja itself (the package imported by a plain
# Python) is expected, and a lone module (``__init__``, for example loaded by a
# test runner that collects this folder) has no package to import from.  Any
# other import error is a real defect: it propagates, so Binary Ninja logs it
# with its traceback instead of the plugin silently missing.
try:
    from .legacy_demangler.plugin import register as _r

    _r()
except ImportError as _exc:
    if __package__ and (_exc.name or "").partition(".")[0] != "binaryninja":
        raise
