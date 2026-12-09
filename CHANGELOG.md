# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[PEP 440](https://peps.python.org/pep-0440/).

## [0.1.1] - 2026-12-09

### Fixed

- pydoc (`python -m pydoc py27dict`, `help(py27dict)`) and anything else that walks module globals, such
  as `inspect.getmembers(py27dict, inspect.isfunction)` or an API scan that calls `isinstance()` on every
  global, no longer crash with `RuntimeError: CowDict storage read directly`. The `LAZY` placeholder,
  which raises on any use but `is`, was a global of `py27dict` and `py27dict._cow`. It is now held by a
  private class, and every use of it but `is` still raises.

### Changed

- `LAZY` is no longer in `dir(py27dict)` or `py27dict.__all__`, so `from py27dict import *` no longer
  binds it. `py27dict.LAZY` and `from py27dict import LAZY` still work, through a module `__getattr__`.
  `py27dict._cow.LAZY` is gone.

## [0.1.0] - 2026-12-09

### Added

- The package builds with maturin: a Rust module, `py27dict._native` (PyO3), plus a pure-Python part.
- `py27_hash` and `KeyTable`: the CPython 2.7 dict key table with py27hash's hashing of `str` and `int`
  keys.
  A `str` hash follows the platform's C `long` as py27hash's does (32 bits on Windows).
- `Flavor`: registers the dict type, key-table type and atom types of a Python 2.7 dict implementation,
  with a native `Flavor.deepcopy` for them and event counters for tests.
- `CowDict`: a dict level whose items are frozen natively and shared copy-on-write between deep copies,
  with a cached Python predicate (`keys_to_check`), the loud `LAZY` placeholder and every `dict` method
  overridden or vetted.
- Wheels for CPython 3.10 to 3.14 and free-threaded 3.14 on Linux, macOS and Windows, published through
  PyPI trusted publishing.

## [0.0.1] - 2026-12-09

### Added

- A placeholder release with no implementation, to claim the name on PyPI.
