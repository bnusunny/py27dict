"""Shared test helpers: a canonical form that compares two object trees exactly."""

from collections import OrderedDict
from typing import Any

from py27dict import CowDict
from reference import Py27Dict, Py27Keys, Py27LongInt, Py27UniStr

ATOM_TYPES = (str, Py27UniStr, int, bool, float, type(None), Py27LongInt)


class ListSub(list):  # type: ignore[type-arg]
    """A list subclass: py27dict keeps it opaque."""


class Obj:
    """A plain object with an attribute: py27dict keeps it opaque."""

    def __init__(self, v: Any) -> None:
        self.v = v


def table(keys: Any) -> tuple[Any, ...]:
    """A reference Py27Keys, slot for slot, with its attribute names (`_readd_is_same` is a cache)."""
    assert type(keys) is Py27Keys, type(keys)
    attrs = sorted(set(vars(keys)) - {"_readd_is_same"})
    slots = [(i, "<dummy>" if v is Py27Keys.DUMMY else (type(v).__name__, v)) for i, v in sorted(keys.keyorder.items())]
    return attrs, slots, keys.size, keys.fill, keys.mask, keys.debug


def table_of(d: Any) -> tuple[Any, ...]:
    return table(d._store.keylist() if isinstance(d, CowDict) else d.keylist)


def canon(x: Any, seen: dict[int, int] | None = None) -> Any:
    """x as plain data: types, Python 2.7 key tables slot for slot, storage order, and which containers
    are the same object (`seen`: id -> index of first visit). A CowDict reads as the Py27Dict it stands
    for (it reads every item)."""
    seen = {} if seen is None else seen
    t = type(x)
    if t in ATOM_TYPES or t is bytes:
        return (t.__name__, x)
    if t is tuple:
        return ("tuple", [canon(v, seen) for v in x])
    if id(x) in seen:
        return ("same as", seen[id(x)])
    seen[id(x)] = len(seen)
    if isinstance(x, CowDict):
        items = [((type(k).__name__, k), canon(x[k], seen)) for k in list(dict.keys(x))]
        return ("Py27Dict", table_of(x), items, ["keylist"])
    if isinstance(x, dict):
        items = [((type(k).__name__, k), canon(v, seen)) for k, v in list(dict.items(x))]
        if t is Py27Dict:
            return ("Py27Dict", table(x.keylist), items, sorted(vars(x).keys()))
        if t is OrderedDict:
            return ("OrderedDict", items)
        return (t.__name__, items)
    if isinstance(x, list):
        return (t.__name__, [canon(v, seen) for v in x])
    if t is set:
        return ("set", sorted(repr(v) for v in x))
    if t is Obj:
        return ("Obj", canon(x.v, seen))
    raise AssertionError(f"unexpected {t}")
