# Test data provenance

The tests ship no binaries and no data files; every input is a symbol name
written into the test modules.

## cwdemangle test cases (CC0-1.0)

- `tests/ld_vectors.py`: `CODEWARRIOR` holds the `test_demangle` cases of
  [cwdemangle](https://github.com/encounter/cwdemangle) by Luke Street (run
  with default options) as `(mangled name, cwdemangle's output, short
  name)`; the short name is this project's addition. `CODEWARRIOR_INVALID`
  holds cwdemangle's "returns None" cases.
- `tests/test_core_codewarrior_extensions.py`,
  `test_metrowerks_extension_types`: the first two assertions are
  cwdemangle's test cases for its `mw_extensions` option.

cwdemangle's README and its crate metadata (`license = "CC0-1.0"`) state
that its author dedicated it to the public domain under the Creative Commons
CC0 1.0 Universal Public Domain Dedication
(https://creativecommons.org/publicdomain/zero/1.0/). These cases are reused
under that dedication, with thanks. The mangled names in them are symbol
names as cwdemangle's tests list them.

## Everything else (this project's own, MIT)

All other mangled names and expected strings in `tests/` were written for
this project (some CodeWarrior names reuse class names from the cwdemangle
cases above): Borland and Delphi names encode declarations made up for the
tests, following the encoding described in Agner Fog's "Calling conventions
for different C++ compilers and operating systems" (section 8.2), and
`tests/test_core_fuzz.py` generates its inputs from a fixed seed. The
expected strings are this plugin's output. They are covered by this
repository's MIT license.

The first release also carried known-answer vectors taken from GNU libiberty's
`testsuite/demangle-expected` and from the test table of the Open Watcom
demangler, Borland names from a runtime symbol list published without a
license, and a few example names quoted from Agner Fog's manual and from
Wikipedia. They were removed or replaced by names written for this project;
no test data from those sources remains.
