# Legacy Demangler

Demangles C++ symbol names from older compilers that Binary Ninja does not
demangle itself: Borland C++ / C++Builder, Delphi and Metrowerks
CodeWarrior.

## Features

- Three schemes, each read by a pure-Python parser (standard library only):
  - **Borland C++** (`@Classes@TList@Add$qqrpv` -> `__fastcall Classes::TList::Add(void *)`),
    including function-pointer parameters with calling conventions, typed
    template values (`Bar<true>`, `Bar<'A'>`, `Bar<(Color)2>`, `Bar<&fn>`) and
    `@$xt$` type descriptors
  - **Delphi**, the same mangling written the Delphi way:
    `Classes.TList.Add(Pointer)`, `Sysutils.Format(const string, const array of const)`,
    `System.Generics.Collections.TList<Integer>.Add(Integer)`, `TypeInfo(Classes.TList)`
  - **CodeWarrior** (`destroy<PUi>__4rstlFPUiPUi` -> `rstl::destroy<unsigned int*>(unsigned int*, unsigned int*)`),
    including this-adjusting and virtual-base thunks (`@4@foo__3BarFv` ->
    `virtual thunk (offset 4) to Bar::foo()`), `@unnamed@...@` anonymous
    namespaces, `__sinit_` static initializers, the `.` code-entry prefix of
    XCOFF/PEF symbols and, optionally, the Metrowerks extension types
    (`__int128`, `__vec2x32float__`)
- **Leading underscores.** On 32-bit Windows/DOS (COFF, PE) and Mach-O the
  compilers prefix every symbol with `_`, but export tables list the names
  without it. CodeWarrior names are therefore read both ways: a special,
  constructor, destructor or operator form wins (`__ct__3FooFv` is
  `Foo::Foo()`, `___ct__3FooFv` too, never `Foo::_ct()`), otherwise the name
  without the prefix (`_bar__3fooFi` is `foo::bar(int)`), except that a name
  starting with two underscores is taken as written when it parses that way
  (`__foo__Fv` is `__foo()`).
- **Types.** Functions get a prototype (parameters, return type, calling
  convention, `this` pointer) only when the mangled name determines it
  completely. That means the name must encode the return type, which only
  CodeWarrior's template function instances do (and its `__sinit_` static
  initializers, which always take and return nothing): a function returning a
  string, dynamic array, interface, Variant, large record or class by value
  receives its result through a hidden argument the name does not show
  (Delphi's `IntToStr(Integer)` really takes `(Integer, UnicodeString*)`).
  For the same reason an encoded class return type gives no prototype, and
  neither does a structure passed by value before other parameters (its size
  is unknown, so the later parameters cannot be placed). The setting **Guess
  Prototypes Without Return Types** (off by default) also builds prototypes
  for the other functions from their parameter list, leaving the return type
  to analysis; that guess is wrong for exactly those functions. A function
  qualified by a class name only gets a prototype when its `this` pointer is
  certain: `const` methods, conversion operators, and Delphi methods of
  classes that other names of the binary prove to be classes (a
  constructor, destructor or virtual table). `Unit.Class.Method` and
  `Unit.Namespace.Routine` (`System.SysUtils.IntToStr`) look alike, so a
  Delphi routine never gets a guessed `Self` from its name alone.
  Constructors and destructors get no prototype, because compilers pass them
  flags the name does not list. Borland's register convention is only used
  when Binary Ninja can express it, and far/huge pointers and pointers to
  members are never guessed. Data symbols get no type: none of these
  schemes encodes a variable's type.
- **Automatic demangling** while binaries load (Binary Ninja's `Demangler`
  interface). Each name is shown as its qualified name plus parameter list
  (`Classes::TList::Add(void *)`); return types and calling conventions are
  never part of the name, so the Symbols list keeps the class structure.
- **Borland names are written per binary.** Every Borland name can be
  written as a C++ signature or as a Delphi path. Demangle All Symbols and
  the preview read all of the binary's names first; Demangle Symbol Here and
  the Look Up commands use the choice Demangle All Symbols recorded for the
  file, or else read all of the binary's names the same way (in the
  background). C++Builder-only names (type descriptors, `__cdecl` methods,
  the C++Builder runtime such as `___CPPdebugHook`) choose C++ signatures and
  Delphi-only names (linker procedures, `TypeInfo`) Delphi paths; otherwise
  every name votes for the rendering it looks like. Automatic demangling
  cannot see the whole binary in advance; it uses the choice recorded by an
  earlier command on the file, or else the votes of the names seen so far
  in the file (C++Builder runtime names included), or the Borland Name
  Style setting.
- Itanium (`_Z...`) and Microsoft (`?...`) names are never claimed, and
  automatic demangling leaves ordinary C identifiers alone (`tmp__l`,
  `xyz__1a`).
- The commands rename auto-defined symbols whose names were never demangled
  or were demangled by this plugin's automatic demangler, and symbols they
  renamed before; names set by the user or by another source (debug
  information) are left alone. Symbols keep their address and raw name, and
  an `@IAT` suffix is preserved. Symbols that already have the right name
  (usually from automatic demangling) are not renamed but still get the
  signature comment and the type the settings ask for.
- Every command that changes the file is one undo step and is recorded in the
  database, so it can be reverted later, also after reopening the file.
- Parsers bounds-check their input, limit work per name and reject malformed
  names with their own `ParseError`; nothing is executed and no network access
  is made.

## Installation

- **Extension Manager:** `Plugins > Manage Extensions`, search for
  `Legacy Demangler` and install it (once it is listed there).
- **Manually:** clone or unpack this repository into the Binary Ninja user
  plugin folder (`Plugins > Open Plugin Folder...`) and restart Binary Ninja:

  ```
  git clone https://github.com/y637F9QQ2x/legacy-demangler
  ```

Requires Binary Ninja build 10601 or newer with Python 3. There are no Python
dependencies outside the standard library.

## Usage

Commands are under **Plugins > Legacy Demangler**; the two "Here" commands
are also in the right-click menu of a disassembly or linear view.

| Command | What it does |
|---|---|
| **Plugins > Legacy Demangler > Demangle All Symbols** | Renames every symbol with a mangled name in an enabled scheme, adds the signature comments and types the settings ask for (also to symbols that already have the demangled name) and reports what it did (runs in the background and can be cancelled; a cancelled run changes nothing). |
| **Plugins > Legacy Demangler > Demangle Symbol Here** | The same for the symbol at the selected address, or the symbols the instruction there references (a call or a data reference), resolved with the whole binary's names. If there is nothing to do, a message says why. |
| **Plugins > Legacy Demangler > Look Up Mangled Name...** | Prompts for a mangled name and shows every scheme that accepts it, marking the interpretation the commands would choose for this binary (from its recorded choices or its names) and why. Changes nothing. |
| **Plugins > Legacy Demangler > Look Up Mangled Name Here** | The same for the mangled name at (or referenced from) the selected address. |
| **Plugins > Legacy Demangler > List Mangled Symbols (Preview)** | A dry run of Demangle All Symbols: every mangled symbol with its current name, what the command would do with it, the prototype it would apply and how many signature comments it would add. Addresses are links. Long names are shortened in the table, and a very large preview lists only its first rows. Changes nothing. |
| **Plugins > Legacy Demangler > Revert Demangled Names** | Restores the names that the commands replaced in this file, removes the signature comments and variable types they added (if still unchanged) and reports function prototypes it had to keep (Binary Ninja cannot remove a user prototype; use Undo right after a command for that). Runs in the background and can be cancelled; a cancelled run changes nothing. |

Results of the Look Up commands and the preview open in a report window; the
outcome of Demangle Symbol Here is written to the log (Window > Log). The
commands that read all of the binary's names, and Revert Demangled Names, run
as background tasks.

The record of what the commands changed is stored in the database (metadata
key `legacy_demangler.state`). If it was written by a newer version of
Legacy Demangler, the commands that change names refuse to run instead of
replacing it; a record that cannot be read at all is kept under the
metadata key `legacy_demangler.state.unreadable` before a command replaces
it. Records written by the first release are read as they are, including the
names it renamed in the schemes that were removed since (see Limitations),
so Revert Demangled Names still restores those.

### How automatic demangling and the commands work together

Automatic demangling (on by default) names symbols while the binary loads.
Because it decides each name on its own, a Borland name early in the file
may be written in a different style from the one the rest of the binary
turns out to use. Run **Demangle All Symbols** afterwards: it re-resolves the
automatically demangled names with the votes of the whole binary and only
renames those whose rendering changes (the report says how many); the others
keep their names and get the signature comments and types the settings ask
for. **Revert Demangled Names** then returns to the automatic names (and
removes those comments); to see the raw names again, turn Automatic
Demangling off for that file (open it with **File > Open with Options**) or
globally.

Settings changes apply to the commands at once and to automatic demangling of
binaries opened afterwards; no restart is needed. Every setting can also be
set for a single file (Open with Options) or a project.

## Settings

All settings are in the group **Legacy Demangler** (keys `legacy_demangler.*`).

| Setting | Key | Default | Meaning |
|---|---|---|---|
| Enable Borland C++ | `legacy_demangler.enableBorland` | on | Demangle Borland C++ names. Borland C++ and Delphi are two ways of writing the same mangling: with only Delphi on, every Borland name is written as a Delphi path. |
| Enable Delphi | `legacy_demangler.enableDelphi` | on | Demangle Delphi names. With only Borland C++ on, every Borland name is written as a C++ signature, whatever Borland Name Style says. |
| Enable CodeWarrior | `legacy_demangler.enableCodeWarrior` | on | Demangle CodeWarrior names. |
| Borland Name Style | `legacy_demangler.borlandStyle` | `auto` | `auto` (decide per binary), `borland` (C++ signatures) or `delphi` (Delphi paths). |
| Leading Underscore of CodeWarrior Names | `legacy_demangler.leadingUnderscore` | `auto` | `auto` reads names with and without one leading `_` on 32-bit Windows/DOS (COFF, PE) and Mach-O, keeping unprefixed export-table names (see Leading underscores above); `strip` does so on every platform and `keep` never removes it. |
| Metrowerks Extension Types | `legacy_demangler.metrowerksExtensions` | off | Decode CodeWarrior's `1` (`__int128`) and `2` (`__vec2x32float__`) type codes. |
| Automatic Demangling | `legacy_demangler.automaticDemangling` | on | Demangle names while binaries load. |
| Parameters in Automatically Demangled Names | `legacy_demangler.automaticParameters` | on | Append the parameter list to automatically demangled names. |
| Apply Types from Demangled Names | `legacy_demangler.applyTypes` | on | Apply prototypes when the name determines them completely (see Types above; the commands never replace a type the user set). |
| Guess Prototypes Without Return Types | `legacy_demangler.guessPrototypes` | off | Also give functions whose names do not encode the return type a prototype from their parameter list. Wrong for functions that return a string, dynamic array, interface, Variant, large record or class by value (hidden result argument). |
| Add Signature Comments | `legacy_demangler.addComments` | off | The commands also write the full signature as a comment where there is none, also at symbols that already have the demangled name. |

The settings Enable Watcom C++, Enable GNU v2 and Fallback for Names Valid
in Both CodeWarrior and GNU v2 of the first release belonged to the schemes that
were removed; values stored for them are ignored.

## Limitations

- Watcom C++ and GNU g++ 2.x ("GNU v2") names are not demangled. The first
  release also handled them, but that code followed the reference
  demanglers so closely that it has been removed out of respect for their
  authors and licenses: GNU libiberty's `cplus-dem.c` (Free Software
  Foundation, LGPL) and the Open Watcom demangler
  (`bld/lib_misc/c/demangle.c` in
  [Open Watcom V2](https://github.com/open-watcom/open-watcom-v2), Sybase
  Open Watcom Public License 1.0). For those names, please use the
  original tools: `c++filt --format=gnu` from a
  [GNU Binutils](https://www.gnu.org/software/binutils/) release (GPL) that
  still includes the old demangler, or the Open Watcom tools. A GNU v2
  name that is also valid CodeWarrior syntax (such as `foo__Fii` or
  `next__Q23std8iteratorFv`) is still demangled and shown as CodeWarrior;
  forms that only GNU v2 uses (such as `__3Foo` or `_$_3Foo`) are left as
  they are.
- Only the schemes above are handled. Itanium (`_Z...`) and Microsoft
  (`?...`) names are left to Binary Ninja's own demanglers.
- Names longer than 16,384 characters, names whose demangled text would be
  longer than 65,536 characters, names nested more than 64 levels deep and
  names that need more than a fixed amount of parsing work are left as they
  are. Real compiler output stays far below these limits.
- Types are only applied when the name determines them completely (see Types
  above). In particular there is no prototype for functions whose names do
  not encode the return type (unless Guess Prototypes Without Return Types is
  on), for constructors and destructors, for functions returning a class by
  value or taking one before other parameters, or for functions using far,
  huge or `_seg` pointers, pointers to members, x87 `long double` or a
  calling convention Binary Ninja cannot express on the platform (on 64-bit
  Windows, register, `__stdcall` and `__fastcall` are all the platform's
  default convention, which is used for them; `__fortran` and
  `__interrupt` stay unsupported there). Arrays of
  unknown size or larger than 16 MiB are not applied either, and data
  symbols get no type.
- The Borland mangling does not encode return types, and Delphi constructor
  and destructor names are shown as `Create` and `Destroy`, the names Delphi
  uses by convention; the mangled name does not record the original names.

## Prior art

Legacy Demangler is a small, independent helper, and it owes a great deal
to the people who studied and documented these name manglings. With
sincere thanks to:

- **Agner Fog**, [Calling conventions for different C++ compilers and operating systems](https://www.agner.org/optimize/calling_conventions.pdf):
  its description of the Borland name mangling is the public documentation
  that the Borland C++ and Delphi parsers follow.
- **[cwdemangle](https://github.com/encounter/cwdemangle)** by Luke Street,
  a CodeWarrior demangler that its author has dedicated to the public domain
  (CC0-1.0). The CodeWarrior parser here is a Python adaptation of
  cwdemangle, used under that dedication, and it aims to give the same
  output; cwdemangle's own test cases serve as its known-answer tests (see
  `tests/PROVENANCE.md`). Any mistakes in the adaptation are this project's,
  not cwdemangle's.
- **[Delphinja](https://github.com/psifertex/delphinja)** by Jordan Wiens
  (MIT), a Binary Ninja plugin for Delphi programs that is available in the
  Extension Manager. It decodes the class metadata and type information
  that Delphi writes into the code section, applies class structures,
  names and a typed `Self` from them, registers WARP signature libraries
  built from the Delphi runtime and registers a demangler for Borland
  symbol names. For class metadata and runtime signatures in Delphi
  programs, please use Delphinja. Legacy Demangler works from symbol names
  alone: it writes Borland names as C++ signatures or as Delphi paths
  (chosen per binary), also demangles Metrowerks CodeWarrior names, and its
  commands preview, apply and revert the renames. Both plugins register a
  Binary Ninja demangler for Borland names, and Binary Ninja gives priority
  to the demangler registered most recently. To leave these names to one
  of them while binaries load, turn off the other one's demangler:
  Delphinja's Borland Demangler setting or Legacy Demangler's Automatic
  Demangling setting.
- **[ghidra-borland-demangler](https://github.com/earthsiege2/ghidra-borland-demangler)**
  by earthsiege2, a Borland C++ demangler for Ghidra (its repository has no
  license file).
- Other tools with demanglers for these schemes:
  [IDA](https://docs.hex-rays.com/ida-actions/setdemanglednames) by
  Hex-Rays (commercial), whose built-in demangler handles Borland names,
  and the CodeWarrior demangler in
  [Ghidra-GameCube-Loader](https://github.com/Cuyler36/Ghidra-GameCube-Loader)
  by Cuyler36 (Apache-2.0).

Apart from the cwdemangle adaptation described above, no code or test data
from these projects is used; this implementation follows the public
documentation of the Borland mangling in Agner Fog's manual. Legacy
Demangler is not affiliated with or endorsed by any of the projects,
companies or people named here.

## Development

The demanglers live in `legacy_demangler/core/` and do not import
`binaryninja`; `legacy_demangler/bn_adapter.py` and `legacy_demangler/plugin.py`
are the only modules that do. The tests run without Binary Ninja, against a
stand-in API in `tests/fake_binaryninja/`. The commands CI runs (the core
must keep at least 90% line and branch coverage):

```
python -m pip install pytest "coverage[toml]"
python -m coverage run -m pytest tests/ -v
python -m coverage report
```

Optional environment variables:

| Variable | Effect |
|---|---|
| `LEGACY_DEMANGLER_PERF=1` | Also run the wall-clock bounds of the parser tests (without it only generous limits that catch algorithmic regressions apply). |
| `BN_PYTHON_DIR` | The `python` directory of a Binary Ninja installation. `tests/test_api_conformance.py` compares the stand-in API with its sources (parsed, never imported); without it the usual installation folders are tried, and the test is skipped when none is found, as on CI. |

## License

The CodeWarrior parser (`legacy_demangler/core/codewarrior.py`) is adapted
from cwdemangle by Luke Street, which is dedicated to the public domain
under the Creative Commons CC0 1.0 Universal dedication. The CodeWarrior
known-answer tests in `tests/ld_vectors.py` and two extension-type cases in
`tests/test_core_codewarrior_extensions.py` are cwdemangle's test cases,
reused under the same dedication. The other test names were written for this
project. The origin of the test data is recorded in `tests/PROVENANCE.md`.

MIT, see [LICENSE](LICENSE).
