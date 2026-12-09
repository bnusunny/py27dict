"""The invariants CowDict rests on (aws-sam-translator r45/r46's invariant tests, the generic part).

1. A frozen item's storage value, `LAZY`, raises on any use but `is`.
2. Every dict method that reads a value or writes the storage is CowDict's own, or vetted as safe, so a
   new dict method in a later Python fails here until someone looks at it. Nothing is inherited from the
   flavor's dict type.
3. dict's C-level readers (union, copy, `dict()`, `**`, pickle) see what they see on the flavor dict.

(The static scan and the per-event read bound of r45/r46 are about the code that uses a CowDict; they stay
in aws-sam-translator's tests.)
"""

import copy
import json
import pickle
from typing import Any

import pytest
from helpers import table_of
from py27dict import LAZY, CowDict, Lazy, storage_repr
from reference import Paths, Py27Dict, adopt_paths

REFUSED = "CowDict storage read directly; use the mapping methods"


def lazy_paths() -> tuple[Any, Any]:
    """A Paths copy whose items are all frozen (every storage value is LAZY), and its Py27Dict twin."""
    docs = []
    for adopt in (False, True):
        doc = Py27Dict()
        doc["paths"] = Py27Dict()
        doc["paths"]["/a"] = Py27Dict({"get": {"x": 1}})
        doc["paths"]["/b"] = {"post": [1, 2]}
        doc["paths"]["/c"] = {}
        if adopt:
            adopt_paths(doc)
        docs.append(copy.deepcopy(doc)["paths"])
    plain, cow = docs
    assert type(cow) is Paths
    assert all(dict.__getitem__(cow, k) is LAZY for k in dict.keys(cow))
    return plain, cow


def order_and_items(d: Any) -> tuple[Any, Any]:
    return list(d.keys()), [(k, d[k]) for k in d]


USES = {
    "isinstance(x, dict)": lambda x: isinstance(x, dict),
    "isinstance(x, (list, dict))": lambda x: isinstance(x, (list, dict)),
    "x.__class__": lambda x: x.__class__,
    "getattr(x, 'get', None)": lambda x: getattr(x, "get", None),
    "hasattr(x, 'keys')": lambda x: hasattr(x, "keys"),
    "bool(x)": lambda x: bool(x),
    "if x": lambda x: 1 if x else 0,
    "x == {}": lambda x: x == {},
    "{} == x": lambda x: {} == x,
    "x != 1": lambda x: x != 1,
    "hash(x)": lambda x: hash(x),
    "{x}": lambda x: {x},
    "iter(x)": lambda x: iter(x),
    "len(x)": lambda x: len(x),
    "repr(x)": lambda x: repr(x),
    "str(x)": lambda x: str(x),
    "format(x)": lambda x: format(x),
    "f-string": lambda x: f"{x}",
    "copy.copy(x)": lambda x: copy.copy(x),
    "copy.deepcopy(x)": lambda x: copy.deepcopy(x),
    "pickle.dumps(x)": lambda x: pickle.dumps(x),
    "json.dumps(x)": lambda x: json.dumps(x),
    "json.dumps([x])": lambda x: json.dumps([x]),
}


@pytest.mark.parametrize("use", USES.values(), ids=USES.keys())
def test_every_use_but_is_raises(use: Any) -> None:
    with pytest.raises(RuntimeError, match=REFUSED):
        use(LAZY)


def test_what_stays_safe() -> None:
    assert type(LAZY) is Lazy  # exact-type checks never look at the object's attributes
    assert isinstance(LAZY, Lazy)
    assert storage_repr(LAZY) == "<frozen item>"
    assert storage_repr({"a": 1}) == "{'a': 1}"
    assert LAZY in [LAZY]  # containers compare by identity first
    assert dict.fromkeys(["/a"], LAZY)["/a"] is LAZY


def test_a_raw_storage_read_raises() -> None:
    _, cow = lazy_paths()
    raw = dict.get(cow, "/a")
    with pytest.raises(RuntimeError, match=REFUSED):
        isinstance(raw, dict)
    with pytest.raises(RuntimeError, match=REFUSED):
        json.dumps(dict(dict.items(cow)))
    assert isinstance(cow["/a"], Py27Dict)  # through the methods: the item


# dict's or object's own attributes (dir(dict)) that a CowDict does not override, and why each is safe:
# none reads a value or writes the storage past CowDict's methods.
SAFE = {
    "__class__": "the type",
    "__class_getitem__": "dict[...] typing alias",
    "__contains__": "keys only (the storage holds every key)",
    "__len__": "the number of keys",
    "__sizeof__": "the storage's size",
    "__reversed__": "keys only (in storage order, as on the reference Py27Dict)",
    "__new__": "allocates empty storage; __init__ or adopt fills it",
    "fromkeys": "on a dict subclass, builds cls() and fills it with __setitem__ (tested below)",
    "__lt__": "dict defines no ordering: NotImplemented",
    "__le__": "dict defines no ordering: NotImplemented",
    "__gt__": "dict defines no ordering: NotImplemented",
    "__ge__": "dict defines no ordering: NotImplemented",
    "__getattribute__": "instance attributes; no storage",
    "__setattr__": "instance attributes; no storage",
    "__delattr__": "instance attributes; no storage",
    "__dir__": "attribute names",
    "__doc__": "the docstring",
    "__format__": "object's: str(self), which is CowDict.__str__",
    "__getstate__": "object's: the instance __dict__ (_store, _mat, _pending), no storage values; copy and "
    "pickle use CowDict's __copy__, __deepcopy__ and __reduce_ex__ first",
    "__init_subclass__": "class creation",
    "__subclasshook__": "isinstance/issubclass hook",
}

OVERRIDES = [
    "__init__",
    "__getitem__",
    "get",
    "__setitem__",
    "__delitem__",
    "update",
    "setdefault",
    "pop",
    "popitem",
    "clear",
    "keys",
    "__iter__",
    "values",
    "items",
    "copy",
    "__copy__",
    "__reduce__",
    "__reduce_ex__",
    "__str__",
    "__repr__",
    "__or__",
    "__ror__",
    "__ior__",
    "__eq__",
    "__ne__",
    "__hash__",
    "__deepcopy__",
]


def owner(name: str) -> type:
    return next(c for c in Paths.__mro__ if name in c.__dict__)


def test_dir_dict() -> None:
    """Fails on a dict method nobody has looked at: a new one in a later Python, or a removed override."""
    unvetted = []
    for name in dir(dict):
        o = owner(name)
        if o in (Paths, CowDict):
            continue  # CowDict's own (tests in test_cow.py)
        if o in (dict, object) and name in SAFE:
            continue
        unvetted.append(f"{name} (from {o.__name__})")
    assert unvetted == [], "classify these in SAFE, or override them on CowDict"


@pytest.mark.parametrize("name", OVERRIDES)
def test_cowdict_overrides(name: str) -> None:
    assert name in CowDict.__dict__, name
    assert owner(name) is CowDict, name


def test_union_matches_py27dict() -> None:
    plain, cow = lazy_paths()
    for got, want in (
        (cow | {"/z": 1}, plain | {"/z": 1}),
        ({"/y": 2} | cow, {"/y": 2} | plain),
        (Py27Dict({"/y": 2}) | cow, Py27Dict({"/y": 2}) | plain),
    ):
        assert type(got) is type(want)
        assert list(got.items()) == list(want.items())
    assert cow.__or__(1) is NotImplemented and cow.__ror__(1) is NotImplemented
    # |= on a CowDict writes through __setitem__: the native key table and _mat see the new key. (dict's
    # own |=, which Py27Dict inherits, writes the storage past the key table.)
    plain, cow = lazy_paths()
    cow |= {"/z": {"n": 1}}
    plain.update({"/z": {"n": 1}})
    assert type(cow) is Paths
    assert cow._mat == {"/z"}
    assert table_of(cow) == table_of(plain)
    assert order_and_items(cow) == order_and_items(plain)
    assert order_and_items(copy.deepcopy(cow)) == order_and_items(plain)


def test_other_c_level_reads_go_through_the_methods() -> None:
    def into_dict(d: Any) -> Any:
        out: dict[Any, Any] = {}
        dict.update(out, d)
        return out

    for f in (dict.copy, dict, lambda d: {**d}, into_dict, copy.copy):
        plain, cow = lazy_paths()
        got, want = f(cow), f(plain)
        assert type(got) is type(want)
        assert json.dumps(got) == json.dumps(want)
    plain, cow = lazy_paths()
    assert pickle.loads(pickle.dumps(cow)) == pickle.loads(pickle.dumps(plain))
    plain, cow = lazy_paths()
    assert cow.__reduce__()[:2] == plain.__reduce__()[:2]
    made = Paths.fromkeys(["/a", "/b"], 1)
    assert type(made) is Paths
    assert table_of(made) == table_of(Py27Dict.fromkeys(["/a", "/b"], 1))
    assert made._mat == {"/a", "/b"}
