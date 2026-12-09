"""CowDict: a dict level whose items are shared copy-on-write between deep copies."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any, ClassVar, NoReturn

from py27dict._native import Flavor, Store

_REFUSED = "CowDict storage read directly; use the mapping methods"


def _refuse(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise RuntimeError(_REFUSED)


class Lazy:
    """
    The type of `LAZY`, the storage value of a CowDict item that is still frozen. Only `is LAZY` may
    touch it: every other use raises RuntimeError, so code that reads CowDict storage past its methods
    (`dict.get(d, k)`, `dict.items(d)`, C code walking the storage) fails instead of going on with a wrong
    value. That includes attribute access, and so isinstance() against any other class (it falls back to
    `__class__`, and swallows only AttributeError), copy and pickle (they look up `__deepcopy__` and
    `__reduce_ex__`), and json (its error message reads `__class__`). Operators it does not define (`<`,
    `+`, `[k]`) raise TypeError. Name a storage value with `storage_repr`.
    """

    __slots__ = ()
    __getattribute__ = __bool__ = __eq__ = __ne__ = __hash__ = _refuse
    __iter__ = __len__ = __repr__ = __str__ = __format__ = _refuse
    __reduce__ = __reduce_ex__ = __copy__ = __deepcopy__ = _refuse


class _Placeholder:
    """
    Holds `LAZY`, the one Lazy instance, as `_Placeholder.LAZY`. It is not a module global, and not an
    attribute of a public class: pydoc, help(), inspect.getmembers() and isinstance() scans walk those,
    and would call isinstance() or repr() on it, which raise. They skip a private class's members.
    `py27dict.LAZY` gives it through the package's module `__getattr__`.
    """

    __slots__ = ()
    LAZY: ClassVar[Lazy] = Lazy()


def storage_repr(value: Any) -> str:
    """repr() of one CowDict storage value, for debugging: LAZY itself refuses repr()."""
    return "<frozen item>" if value is _Placeholder.LAZY else repr(value)


class CowDict(dict):  # type: ignore[type-arg]
    """
    One level of a document (for example the "paths" of a Swagger document) as a dict whose items are
    shared copy-on-write between deep copies, and whose keys iterate in Python 2.7 order.

    Subclass it with a `flavor` (a `py27dict.Flavor`, which names the dict type it stands for), usually
    together with that type, so isinstance checks keep passing::

        class Paths(CowDict, Py27Dict):
            flavor = Flavor(Py27Dict, Py27Keys, atoms=(Py27UniStr, Py27LongInt))

    It behaves as the flavor's dict type would, holding the same items:

    - The dict's own storage holds every key, so len, `in`, json and C code that sizes the dict see the
      real thing. A storage value is the item's real object (read or written since the last copy) or
      `LAZY`, for an item frozen in the native store.
    - The Python 2.7 key table is native: `keys()`, iteration, `values()` and `items()` follow it, and
      return lists, as Python 2.7 does.
    - Reading a frozen item builds fresh objects, exactly what `copy.deepcopy` of the item would have
      built (dict types, key tables slot for slot, storage order, shared sub-objects).
    - `copy.deepcopy` freezes the items read or written since the last copy and shares the frozen ones,
      so it costs O(items read) plus O(keys) of native and C work, not a walk of every item. When those
      items share a container with each other or with the deep copy's memo, it returns a whole deep copy
      as the flavor's dict type instead (as a deep copy of that type would come out).
    - `copy.copy`, `.copy()`, pickle, `|` and `str()` act on the equivalent flavor dict (`as_base()`), so
      they return that type.

    Nothing may read the storage past these methods: it would see LAZY, which raises. See the README for
    the guarantees and the known gaps.
    """

    flavor: ClassVar[Flavor]
    _store: Store
    _mat: set[Any]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        dict.__init__(self)
        self._store = Store(self.flavor)
        self._mat = set()
        self.update(*args, **kwargs)

    @classmethod
    def adopt(cls, source: Any) -> Any:
        """
        A CowDict with the items and the key table of `source`, an object of exactly the flavor's dict
        type that nothing else refers to (it gives up its items). Returns `source` itself when it cannot
        be adopted: another type, another attribute than its key table, or a key that is not an atom str
        or int.
        """
        f = cls.flavor
        if type(source) is not f.dict_type or source.__dict__.keys() != {f.keys_attr}:
            return source
        store = Store.from_keys(f, getattr(source, f.keys_attr))
        if store is None:
            return source
        new = cls.__new__(cls)
        new._store = store
        new._mat = set(dict.keys(source))
        dict.update(new, dict.items(source))  # storage order, as a copy keeps it
        return new

    def __getitem__(self, key: Any) -> Any:
        v = dict.__getitem__(self, key)
        if v is _Placeholder.LAZY:
            v = self._store.materialize(key)
            dict.__setitem__(self, key, v)
            self._mat.add(key)
        return v

    def get(self, key: Any, default: Any = None) -> Any:
        return self[key] if key in self else default  # noqa: SIM401  (this is get)

    def __setitem__(self, key: Any, value: Any) -> None:
        self._store.add(key)  # first: it refuses a key the table cannot hold
        dict.__setitem__(self, key, value)
        self._mat.add(key)

    def __delitem__(self, key: Any) -> None:
        dict.__delitem__(self, key)
        self._store.remove(key)
        self._mat.discard(key)

    def update(self, *args: Any, **kwargs: Any) -> None:
        for arg in args:
            pairs: Iterable[tuple[Any, Any]] = arg
            if isinstance(arg, dict):
                self._store.merge(list(arg.keys()))  # the presize Python 2.7 does for a dict
                pairs = arg.items()
            for k, v in pairs:
                self[k] = v
        for k, v in kwargs.items():
            self[k] = v

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]

    def pop(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            return default
        value = self[key]
        del self[key]
        return value

    def popitem(self) -> Any:
        """The first item in Python 2.7 order, removed; None when empty (as py27hash's popitem)."""
        if not self:
            return None
        key = self._store.order()[0]
        value = self[key]
        del self[key]
        return key, value

    def clear(self) -> None:
        dict.clear(self)
        self._store = Store(self.flavor)
        self._mat = set()

    def keys(self) -> list[Any]:  # type: ignore[override]
        return self._store.order()

    def __iter__(self) -> Iterator[Any]:
        return iter(self._store.order())  # a snapshot, as a Python 2.7 dict's keys() list

    def values(self) -> list[Any]:  # type: ignore[override]
        return [self[k] for k in self._store.order()]

    def items(self) -> list[tuple[Any, Any]]:  # type: ignore[override]
        return [(k, self[k]) for k in self._store.order()]

    def as_base(self) -> Any:
        """The equivalent object of the flavor's dict type: this key table, and the same item objects
        (every item read)."""
        f = self.flavor
        cls = f.dict_type
        new = cls.__new__(cls)
        setattr(new, f.keys_attr, self._store.keylist())
        for k in list(dict.keys(self)):  # storage order, as a copy keeps it
            dict.__setitem__(new, k, self[k])
        return new

    def copy(self) -> Any:
        return self.as_base().copy()

    def __copy__(self) -> Any:
        return self.copy()

    def __reduce_ex__(self, protocol: Any) -> Any:
        return self.as_base().__reduce_ex__(protocol)

    def __reduce__(self) -> Any:
        return self.as_base().__reduce__()

    def __str__(self) -> str:
        return str(self.as_base())

    def __repr__(self) -> str:
        return repr(self.as_base())

    # dict union, as on the equivalent flavor dict. dict's own `|` reads a subclass that overrides
    # __iter__ through keys() and __getitem__, but its `|=` writes the storage past __setitem__ (past the
    # key table and _mat): both are overridden.
    def __or__(self, other: Any) -> Any:
        if not isinstance(other, dict):
            return NotImplemented
        return dict.__or__(self.as_base(), other)

    def __ror__(self, other: Any) -> Any:
        if not isinstance(other, dict):
            return NotImplemented
        return dict.__or__(other, self.as_base())

    def __ior__(self, other: Any) -> CowDict:
        self.update(other)
        return self

    def __eq__(self, other: object) -> bool:
        for k in self._store.order():
            self[k]  # read
        if isinstance(other, CowDict):
            for k in other._store.order():
                other[k]
        return dict.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = None

    def keys_to_check(self, passes: Callable[[Any], bool]) -> list[Any]:
        """
        The keys, in Python 2.7 order, whose item a check must still see: every item read or written since
        the last copy, and every frozen item `passes` refuses. `passes` gets fresh objects for the item
        (what a read would give; they are dropped afterwards), returns whether the check passes, and must
        not depend on Python 2.7 slot order. Its answer is cached on the frozen item, which every copy that
        has not read it shares, so each frozen item is checked once per predicate object. Which frozen
        items are not yet known to pass is kept natively, in the copy's own pass over its keys, so a copy
        costs no Python work for it. An exception from `passes` propagates, and nothing is cached.
        """
        return self._store.keys_to_check(passes, self._mat)

    def __deepcopy__(self, memo: dict[int, Any]) -> Any:
        mat = self._mat
        store = self._store.deepcopy([(k, dict.__getitem__(self, k)) for k in mat], memo)
        if store is None:
            # The read items share a container (a deep copy keeps it shared): copy as the flavor's dict.
            return self.flavor.deepcopy(self.as_base(), memo)
        cls = type(self)
        new = cls.__new__(cls)
        new._store = store
        new._mat = set()
        dict.update(new, dict.fromkeys(dict.keys(self), _Placeholder.LAZY))
        return new
