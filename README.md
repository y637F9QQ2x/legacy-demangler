# Legacy Demangler

Demangles C++ symbol names from older compilers that Binary Ninja does not
demangle itself: Borland C++ / C++Builder, Delphi, Watcom C/C++, Metrowerks
CodeWarrior and GNU g++ 2.x ("GNU v2").

## Features

- Five schemes, each an independent pure-Python parser (standard library only):
  - **Borland C++** (`@Classes@TList@Add$qqrpv` -> `__fastcall Classes::TList::Add(void *)`),
    including function-pointer parameters with calling conventions, typed
    template values (`Bar<true>`, `Bar<'A'>`, `Bar<(Color)2>`, `Bar<&fn>`) and
    `@$xt$` type descriptors
  - **Delphi**, the same mangling written the Delphi way:
    `Classes.TList.Add(Pointer)`, `Sysutils.Format(const string, const array of const)`,
    `System.Generics.Collections.TList<Integer>.Add(Integer)`, `TypeInfo(Classes.TList)`
  - **Watcom C++** (`W?foo$:Bar$n(ii)v` -> `void __near Bar::foo( int, int )`)
  - **CodeWarrior** (`destroy<PUi>__4rstlFPUiPUi` -> `rstl::destroy<unsigned int*>(unsigned int*, unsigned int*)`),
    including this-adjusting and virtual-base thunks (`@4@foo__3BarFv` ->
    `virtual thunk (offset 4) to Bar::foo()`), `@unnamed@...@` anonymous
    namespaces, `__sinit_` static initializers, the `.` code-entry prefix of
    XCOFF/PEF symbols and, optionally, the Metrowerks extension types
    (`__int128`, `__vec2x32float__`)
  - **GNU v2** (`bar__3fooi` -> `foo::bar(int)`), including the `-fsquangle`
    compression codes (`K`, `B`, `n`) of egcs and gcc 2.9x, template template
    parameters, and the leading underscore of COFF/PE (DJGPP, MinGW, Cygwin)
    and Mach-O targets
- **Leading underscores.** On 32-bit Windows/DOS (COFF, PE) and Mach-O the
  compilers prefix every symbol with `_`, but export tables list the names
  without it. GNU v2 and CodeWarrior names are therefore read both ways: a
  special, constructor, destructor or operator form wins (`__ct__3FooFv` is
  `Foo::Foo()`, `___ct__3FooFv` too, never `Foo::_ct()`), otherwise the name
  without the prefix (`_bar__3fooi` is `foo::bar(int)`), except that a name
  starting with two underscores is taken as written when it parses that way
  (`__foo__Fv` is `__foo()`). Readings with a stray underscore, such as
  `Foo::___vt` for `___vt__3Foo` (the prefixed `__vt__3Foo`), are never
  produced.
- **Types.** Functions get a prototype (parameters, return type, calling
  convention, `this` pointer) and data symbols a variable type only when the
  mangled name determines them completely. For functions that means the name
  must encode the return type, which only Watcom names and the template
  function instances of GNU v2 and CodeWarrior do: a function returning a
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
  certain: `const` methods, conversion operators, g++ 2.x non-static
  members, and Delphi methods of classes that other names of the binary
  prove to be classes (a constructor, destructor or virtual table). `Unit.Class.Method`
  and `Unit.Namespace.Routine` (`System.SysUtils.IntToStr`) look alike, so a
  Delphi routine never gets a guessed `Self` from its name alone. Constructors
  and destructors get no prototype, because compilers pass them flags the
  name does not list. Borland's register convention is only used when Binary
  Ninja can express it, and far/huge pointers and pointers to members are
  never guessed.
- **Automatic demangling** while binaries load (Binary Ninja's `Demangler`
  interface). Each name is shown as its qualified name plus parameter list
  (`Classes::TList::Add(void *)`); return types and calling conventions are
  never part of the name, so the Symbols list keeps the class structure.
- **Ambiguous names are resolved per binary.** `get__Fv` is `get()` in
  CodeWarrior and `get(void)` in GNU v2, and Borland names can be written as
  C++ or Delphi. Demangle All Symbols and the preview read all of the
  binary's names first; Demangle Symbol Here and the Look Up commands use
  the choices Demangle All Symbols recorded for the file, or else read all
  of the binary's names the same way (in the background). Names only one
  scheme accepts vote, C++Builder-only names (type descriptors, `__cdecl` methods,
  the C++Builder runtime such as `___CPPdebugHook`) choose C++ signatures
  and Delphi-only names (linker procedures, `TypeInfo`) Delphi paths.
  Automatic demangling cannot see the whole binary in advance; it uses the
  preferences recorded by an earlier command on the file, or else the votes
  of the names seen so far in the file (C++Builder runtime names included),
  or the fallback settings.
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

## Usage

Commands are under **Plugins > Legacy Demangler**; the two "Here" commands
are also in the right-click menu of a disassembly or linear view.

| Command | What it does |
|---|---|
| **Demangle All Symbols** | Renames every symbol with a mangled name in an enabled scheme, adds the signature comments and types the settings ask for (also to symbols that already have the demangled name) and reports what it did (runs in the background and can be cancelled; a cancelled run changes nothing). |
| **Demangle Symbol Here** | The same for the symbol at the selected address, or the symbols the instruction there references (a call or a data reference), resolved with the whole binary's names. If there is nothing to do, a message says why. |
| **Look Up Mangled Name...** | Prompts for a mangled name and shows every scheme that accepts it, marking the interpretation the commands would choose for this binary (from its recorded choices or its names) and why. Changes nothing. |
| **Look Up Mangled Name Here** | The same for the mangled name at (or referenced from) the selected address. |
| **List Mangled Symbols (Preview)** | A dry run of Demangle All Symbols: every mangled symbol with its current name, what the command would do with it, the prototype or variable type it would apply and how many signature comments it would add. Addresses are links. Changes nothing. |
| **Revert Demangled Names** | Restores the names that the commands replaced in this file, removes the signature comments and variable types they added (if still unchanged) and reports function prototypes it had to keep (Binary Ninja cannot remove a user prototype; use Undo right after a command for that). |

Results of the Look Up commands and the preview open in a report window; the
outcome of Demangle Symbol Here is written to the log (Window > Log). The
commands that read all of the binary's names run as background tasks.

### How automatic demangling and the commands work together

Automatic demangling (on by default) names symbols while the binary loads.
Because it decides each name on its own, an ambiguous name early in the file
may get the fallback interpretation. Run **Demangle All Symbols** afterwards:
it re-resolves the automatically demangled names with the votes of the whole
binary and only renames those whose interpretation changes (the report says
how many); the others keep their names and get the signature comments and
types the settings ask for. **Revert Demangled Names** then returns to the
automatic names (and removes those comments); to
see the raw names again, turn Automatic Demangling off for that file (open it
with **File > Open with Options**) or globally.

Settings changes apply to the commands at once and to automatic demangling of
binaries opened afterwards; no restart is needed. Every setting can also be
set for a single file (Open with Options) or a project.

### Settings (group Legacy Demangler)

| Setting | Default | Meaning |
|---|---|---|
| Enable Borland C++ / Delphi / Watcom C++ / CodeWarrior / GNU v2 | on | Which schemes are used. Borland C++ and Delphi are two ways of writing the same mangling: with only one of them on, every Borland name is written that way. |
| Borland Name Style | `auto` | `auto` (decide per binary), `borland` (C++ signatures) or `delphi` (Delphi paths). |
| Fallback for Names Valid in Both CodeWarrior and GNU v2 | `codewarrior` | Used when the binary's names give no hint, e.g. `get__Fv` is `get()` (CodeWarrior) or `get(void)` (GNU v2). |
| Leading Underscore of GNU v2 and CodeWarrior Names | `auto` | `auto` reads names with and without one leading `_` on 32-bit Windows/DOS (COFF, PE) and Mach-O, like `c++filt --strip-underscore` but keeping unprefixed export-table names (see Leading underscores above); `strip` does so on every platform and `keep` never removes it. |
| Metrowerks Extension Types | off | Decode CodeWarrior's `1` (`__int128`) and `2` (`__vec2x32float__`) type codes. |
| Automatic Demangling | on | Demangle names while binaries load. |
| Parameters in Automatically Demangled Names | on | Append the parameter list to automatically demangled names. |
| Apply Types from Demangled Names | on | Apply prototypes and variable types when the name determines them completely (see Types above; the commands never replace a type the user set). |
| Guess Prototypes Without Return Types | off | Also give functions whose names do not encode the return type a prototype from their parameter list. Wrong for functions that return a string, dynamic array, interface, Variant, large record or class by value (hidden result argument). |
| Add Signature Comments | off | The commands also write the full signature as a comment where there is none, also at symbols that already have the demangled name. |

## Development

The demanglers live in `legacy_demangler/core/` and do not import
`binaryninja`; `legacy_demangler/bn_adapter.py` and `legacy_demangler/plugin.py`
are the only modules that do. The tests run without Binary Ninja, against a
stand-in API in `tests/fake_binaryninja/`:

```
python -m pytest tests/
```

## License

MIT License, Copyright (c) 2026 Kazuma Matsumoto. See `LICENSE`.

Output formats follow the Open Watcom demangler (Watcom), `cwdemangle`
(CodeWarrior) and GNU libiberty `cplus-dem` (GNU v2).
