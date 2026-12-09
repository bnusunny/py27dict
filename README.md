# py27dict

Python 2.7 dict key order for Python 3, in native code (Rust, through PyO3), with a copy-on-write dict
whose deep copies share the items nobody has read.

**Status: 0.1.0, the first release.** The API may still change before 1.0.

## What it is for

Some Python 3 programs must reproduce the key order a Python 2.7 dict had, because that order once fed
something users depend on: a hash, a generated id, the bytes of a serialized document.
[aws-sam-translator](https://github.com/aws/serverless-application-model) is one: it keeps Python 2.7
order so that the logical ids it derives from a Swagger document (for example of an
`AWS::ApiGateway::Deployment`) stay stable. It does that with pure-Python classes (`Py27Dict`,
`Py27Keys`, `Py27UniStr`, `Py27LongInt`) built on [py27hash](https://pypi.org/project/py27hash/).

Those emulations are correct but slow when a large document is deep-copied over and over. py27dict gives
such a package three native pieces, without importing it:

1. **`KeyTable`**: the CPython 2.7 dict key table (which slot each key takes, so slot order is Python
   2.7's iteration order), with py27hash's hashing of `str` and `int` keys.
2. **`Flavor`**: a registration of the package's own types (its dict type, its key-table type, and the
   types `copy.deepcopy` returns unchanged). `Flavor.deepcopy` is a native `copy.deepcopy` for them.
3. **`CowDict`**: one level of a document (such as a Swagger document's `paths`) as a dict whose items
   are frozen natively after a deep copy and shared between copies until someone reads them. A read
   builds exactly what `copy.deepcopy` would have built.

Measured in aws-sam-translator on a template with 1,000 API events (`implicit_api`, CPython 3.12), a
translation takes about 21 s with its pure-Python classes, about 4.6 s with the same copy-on-write design
in pure Python, and about 2 s with py27dict.

## How it differs from py27hash

py27hash ports Python 2.7's hash functions (`hash27`) and offers dict and set types that iterate in
Python 2.7 order, all in pure Python. py27dict:

- covers only what a Python 2.7 dict's *order* needs for `str` and `int` keys (hash and slot table), in
  Rust; no float, tuple or bytes keys;
- does not define a dict type of its own: you register yours with a `Flavor`, and py27dict reads and
  builds your objects (dict storage, key tables slot for slot);
- adds a native deep copy and a copy-on-write dict level, which py27hash does not have.

## Installing

```
pip install py27dict
```

Wheels are built for CPython 3.10 to 3.14 (and free-threaded 3.14t) on Linux (x86_64 and aarch64,
manylinux and musllinux), macOS (x86_64 and arm64) and Windows (x64). Elsewhere pip builds the sdist,
which needs a Rust toolchain.

Make it optional in your package: import it in a `try`, and keep your pure-Python path when it is
missing or too old (`py27dict` 0.0.1 is an empty placeholder).

## API

```python
from py27dict import CowDict, Flavor, KeyTable, py27_hash, LAZY, storage_repr
```

### `py27_hash(key) -> int`

The Python 2.7 hash py27hash gives a `str` or `int` key, as an unsigned value
(`ctypes.c_size_t(hash27(key)).value`). For `str` it is CPython 2.7's `string_hash` over code points,
which py27hash returns as a C `long`: 64 bits on Linux and macOS, 32 bits on Windows, so a `str` hash
(and with it the key order) differs between Windows and the other platforms, as it does with py27hash
itself. For `int` it is Python 3's `hash(key)`, as py27hash returns it. Other types raise `TypeError`.

### `KeyTable(keys=None)`

A CPython 2.7 key table. `add(key)`, `remove(key)`, `merge(keys)` (PyDict_Merge's presize, then each
add), `keys()` (Python 2.7 order), `readd()` (the table a deep copy builds: every key re-added in
order), `same(other)` (slot for slot), `slots()` (`[(index, key or None for a deleted slot)]`), `size`,
`fill`, `mask`, `len()`, `in`. Keys are `str` and `int` objects; subclasses are hashed and compared as
their base type; an equal key added again keeps the first object.

### `Flavor(dict_type, keys_type, *, dummy=None, keys_attr="keylist", atoms=())`

Registers one Python 2.7 dict implementation. For aws-sam-translator:

```python
flavor = Flavor(Py27Dict, Py27Keys, atoms=(Py27UniStr, Py27LongInt))
```

What py27dict assumes about the registered types (aws-sam-translator's and py27hash's layout):

- `dict_type` is a `dict` subclass whose instances keep their key table in one instance attribute,
  `keys_attr`, and whose `__deepcopy__` builds `cls.__new__(cls)`, deep-copies each instance attribute,
  then each storage item in storage order, written past `__setitem__`. An instance with any other
  attribute is left to `copy.deepcopy`.
- `keys_type()` builds an empty table; its instances hold `keyorder` (slot index to key, or to `dummy`
  for a deleted key; `dummy` defaults to `keys_type.DUMMY`), `size`, `fill` and `mask`; its
  `__deepcopy__` re-adds the keys one by one in iteration order.
- `atoms` are types, matched exactly, that `copy.deepcopy` returns unchanged (besides `str`, `int`,
  `float`, `bool` and `None`). A `str` or `int` subclass among them may be a key.

Methods:

- `deepcopy(obj, memo=None)`: `copy.deepcopy(obj, memo)`, natively for exact `dict`s and `list`s,
  `dict_type` objects and atoms: the same types, the same key tables slot for slot, the same storage
  order, and the same sharing (it uses and fills the same memo, so it can be mixed with
  `copy.deepcopy`). Anything else, and anything nested more than 400 levels deep, goes through
  `copy.deepcopy` with the same memo.
- `read_table(keys_obj) -> KeyTable | None` and `make_table(table) -> keys_obj`: convert key tables.
- `is_atom(obj)`; the properties `dict_type`, `keys_type`, `keys_attr`, `dummy`, `atoms`.
- `counters()` and `reset_counters()`: event counts, for tests and diagnostics: `reads` (frozen items
  built for a read), `check_reads` and `checks` (for `keys_to_check`), `copies`, `shared_copies`,
  `fallbacks`, `frozen`, `rederived`, `deepcopies`.

### `CowDict`

Subclass it with a `flavor`, usually together with the flavor's dict type so `isinstance` checks keep
passing:

```python
class NativePaths(CowDict, Py27Dict):
    flavor = flavor

doc["paths"] = NativePaths.adopt(doc["paths"])  # a Py27Dict nothing else refers to
copied = copy.deepcopy(doc)                       # the paths items are shared, not walked
```

It behaves as the flavor's dict type holding the same items would:

- `adopt(source)` (classmethod) takes over an object of exactly `dict_type`, or returns it unchanged when
  it cannot (another type, another attribute, or a key that is not an atom `str`/`int`).
- The dict's own storage holds every key, so `len`, `in`, `json` and C code that sizes the dict see the
  real thing. A storage value is the item's real object, or `LAZY` for a frozen item.
- `keys()`, iteration, `values()`, `items()` follow the native Python 2.7 key table and return lists, as
  Python 2.7 does. `get`, `setdefault`, `pop`, `popitem`, `update`, `clear`, `|`, `|=` and `==` are
  overridden; so is every other `dict` method that would read the storage.
- `copy.deepcopy` freezes the items read or written since the last copy and shares the frozen ones. When
  those items share a container with each other or with the deep copy's memo, the copy is a whole deep
  copy as `dict_type` instead (which is what a deep copy of `dict_type` gives).
- `as_base()` is the equivalent `dict_type` object. `copy.copy`, `.copy()`, pickle, `|` and `str()`/
  `repr()` act on it, so they return or print what `dict_type` would.
- `keys_to_check(passes)` returns, in Python 2.7 order, the keys whose items a check must still see:
  the items read or written since the last copy, and the frozen items for which `passes(item)` is false.
  `passes` gets fresh objects (what a read gives; they are dropped afterwards). Its answer is cached on
  the frozen item, which every copy that has not read it shares, so a frozen item is checked once per
  predicate object. It must not depend on the slot order of colliding keys (a copy that re-derives an
  item keeps its cached answer).
- Keys must be `str` or `int` (or atom subclasses of them); any other key raises `TypeError`.

### `LAZY`, `Lazy`, `storage_repr(value)`

`LAZY` is the storage value of a frozen item, and `Lazy` its type. Any use of `LAZY` but `is` raises
`RuntimeError`, so code that reads a CowDict's storage past its methods (`dict.get(d, k)`,
`dict.items(d)`) fails loudly instead of going on with a wrong value. `storage_repr` names a storage value
for debugging.

`py27dict.LAZY` and `from py27dict import LAZY` work, but `LAZY` is not a global of any py27dict module:
the package's module `__getattr__` returns it. It is not in `dir(py27dict)` or `__all__`, so pydoc,
`help()`, `inspect.getmembers()` and scans that call `isinstance()` on every global never meet it.

## Guarantees

For the registered flavor, and documents made of exact `dict`s, `list`s, `dict_type` objects and atoms:

- A read of a frozen item gives what `copy.deepcopy` of the item gave at the time it was frozen: the same
  types, key tables slot for slot (keys, deleted slots, `size`, `fill`, `mask`), storage order, and
  objects shared within the item shared the same way.
- `Flavor.deepcopy` gives what `copy.deepcopy` gives, including what it shares through the memo.
- A deep copy of a CowDict iterates, prints, serializes and compares like a deep copy of the equivalent
  `dict_type` object.

The tests check these against a copy of aws-sam-translator's classes with random documents and random
sequences of copies, reads and edits, comparing every key table slot for slot.

## Known gaps

Three cases where a CowDict copy differs from a `copy.deepcopy` of the `dict_type` object. The tests pin
each one as a strict expected failure. None occurs in aws-sam-translator's 2,067 translator test cases.

- **G1.** A plain container shared between an item and a part of the document that the deep copy reaches
  *after* the CowDict is no longer shared in the copy. The copy checks the memo for containers copied
  before it, but cannot register the ones it freezes.
- **G2.** An object py27dict does not model (anything but exact `dict`, `list`, the flavor's dict type
  with atom `str`/`int` keys, and atoms) is deep-copied on its own when it is frozen and again at each
  read, so its sharing with anything else is lost.
- **G3.** A `dict_type` object inside such an object is re-added twice (freeze and read) where a deep copy
  re-adds it once, so a table that a re-add reorders comes out in another order.

Other limits:

- `reversed()` on a CowDict gives storage order, as it does on aws-sam-translator's `Py27Dict`.
- `popitem()` returns `None` on an empty CowDict, as `Py27Dict.popitem` does.
- A CowDict is not safe to mutate from two threads at once (the native store then raises
  `RuntimeError`); reading and deep-copying shared frozen items from several threads is.

## Supported Pythons

CPython 3.10 to 3.14, and the free-threaded build of 3.14 (the module declares it does not need the
GIL). PyPy is not supported.

## Development

```
python -m venv .venv && . .venv/bin/activate
pip install maturin pytest ruff mypy
maturin develop --release
pytest
cargo test && cargo fmt --check && cargo clippy --all-targets -- -D warnings
ruff check python tests && ruff format --check python tests && mypy
```

## License

Apache License 2.0. The tests carry a copy of aws-sam-translator's Python 2.7 classes
(`tests/reference.py`, Apache-2.0) to test against.
