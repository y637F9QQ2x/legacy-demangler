"""Binary Ninja entry point for Legacy Demangler.

Binary Ninja imports this folder as a package under a name it chooses, so every
import below is relative.
"""

# Loaded as a lone module (``__init__``, for example by a test runner that
# collects this folder) there is no package to import from and nothing to do.
if __package__:
    try:
        from .legacy_demangler.plugin import register as _register
    except ModuleNotFoundError as _error:
        # Only the absence of Binary Ninja itself (the package imported by a
        # plain Python) is expected.  Any other import error is a real defect:
        # it propagates, so Binary Ninja logs it with its traceback instead of
        # the plugin silently missing.
        if _error.name != "binaryninja":
            raise
    else:
        _register()
