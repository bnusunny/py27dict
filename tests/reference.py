"""A reference Python 2.7 dict implementation for the tests: aws-sam-translator's Py27UniStr, Py27LongInt,
Py27Keys and Py27Dict (samtranslator/utils/py27hash_fix.py) and the string hash of its vendored py27hash
(samtranslator/third_party/py27hash/hash.py), copied with their behaviour unchanged (comments and typing
trimmed). Both are Apache-2.0 (aws-sam-translator: Copyright Amazon.com, Inc. or its affiliates).

py27dict does not import aws-sam-translator: the tests register these classes the way a user would.
"""

import copy
import ctypes
from typing import Any

from py27dict import CowDict, Flavor

MINSIZE = 8
PERTURB_SHIFT = 5


def shash(value: Any) -> int:
    length = len(value)
    if length == 0:
        return 0
    x = (value[0] if isinstance(value[0], int) else ord(value[0])) << 7
    for c in value:
        x = (1000003 * x) ^ (c if isinstance(c, int) else ord(c))
    x ^= length
    x &= 0xFFFFFFFFFFFFFFFF
    if x == -1:
        x = -2
    return ctypes.c_long(x).value


def hash27(value: Any) -> int:
    """py27hash's Hash.hash for the key types py27dict takes (str and int). Floats and tuples, which
    py27dict refuses as keys, get Python 3's hash here (py27hash ports their 2.7 hashes): the tests only
    need the reference to hold them."""
    if isinstance(value, (str, bytes)):
        return shash(value)
    return hash(value)


class Py27UniStr(str):
    def __add__(self, other):  # type: ignore[no-untyped-def]
        return Py27UniStr(super().__add__(other))

    def __repr__(self) -> str:
        return "u" + super().encode("unicode_escape").decode("ascii").__repr__().replace("\\\\", "\\")

    def __deepcopy__(self, memo):  # type: ignore[no-untyped-def]
        return self

    def _get_py27_hash(self) -> int:
        h = getattr(self, "_py27_hash", None)
        if h is None:
            self._py27_hash = h = ctypes.c_size_t(hash27(self)).value
        return h  # type: ignore[no-any-return]


class Py27LongInt(int):
    PY2_MAX_INT = 9223372036854775807

    def __repr__(self) -> str:
        if self > Py27LongInt.PY2_MAX_INT:
            return super().__repr__() + "L"
        return super().__repr__()

    def __deepcopy__(self, memo):  # type: ignore[no-untyped-def]
        return self


_DEEPCOPY_RETURNS_SAME = frozenset([str, Py27UniStr, int, bool, float, type(None), Py27LongInt])


def _free_slot(order, h, mask):  # type: ignore[no-untyped-def]
    i = h & mask
    walker, perturb = i, h
    while i in order:
        walker = (walker << 2) + walker + perturb + 1
        i = walker & mask
        perturb >>= PERTURB_SHIFT
    return i


class Py27Keys:
    DUMMY: Any = ["dummy"]
    _LARGE_DICT_SIZE_THRESHOLD = 50000

    def __init__(self) -> None:
        super().__init__()
        self.debug = False
        self.keyorder: dict[int, Any] = {}
        self.size = 0
        self.fill = 0
        self.mask = MINSIZE - 1
        self._readd_is_same: bool | None = None

    def __deepcopy__(self, memo):  # type: ignore[no-untyped-def]
        if self._readd_is_same:
            ret = Py27Keys()
            ret.keyorder, ret.size, ret.fill, ret.mask = dict(self.keyorder), self.size, self.fill, self.mask
            ret._readd_is_same = True
            return ret
        ret = Py27Keys()
        keys = self.keys()
        if all(type(k) in _DEEPCOPY_RETURNS_SAME for k in keys):
            ret._add_all(keys)
        else:
            for k in keys:
                ret.add(copy.deepcopy(k, memo))
        same = ret.keyorder == self.keyorder and (ret.size, ret.fill, ret.mask) == (self.size, self.fill, self.mask)
        self._readd_is_same = same and all(type(k) in _DEEPCOPY_RETURNS_SAME for k in ret.keyorder.values())
        if self._readd_is_same:
            ret._readd_is_same = True
        return ret

    def _add_all(self, keys):  # type: ignore[no-untyped-def]
        mask = self.mask
        order: dict[int, Any] = {}
        hashes: dict[int, int] = {}
        for k in keys:
            h = k._get_py27_hash() if isinstance(k, Py27UniStr) else ctypes.c_size_t(hash27(k)).value
            i = _free_slot(order, h, mask)
            order[i] = k
            hashes[i] = h
            size = len(order)
            if size * 3 >= (mask + 1) * 2:
                request = size * (2 if size > self._LARGE_DICT_SIZE_THRESHOLD else 4)
                newsize = MINSIZE
                while newsize <= request:
                    newsize <<= 1
                mask = newsize - 1
                old, old_hashes = order, hashes
                order, hashes = {}, {}
                for j in sorted(old):
                    h = old_hashes[j]
                    i = _free_slot(order, h, mask)
                    order[i] = old[j]
                    hashes[i] = h
        self.keyorder = order
        self.size = self.fill = len(order)
        self.mask = mask
        self._readd_is_same = None

    def _get_key_idx(self, k):  # type: ignore[no-untyped-def]
        h = k._get_py27_hash() if isinstance(k, Py27UniStr) else ctypes.c_size_t(hash27(k)).value
        i = h & self.mask
        if i not in self.keyorder or self.keyorder[i] == k:
            return i
        freeslot = None
        if i in self.keyorder and self.keyorder[i] is self.DUMMY:
            freeslot = i
        walker = i
        perturb = h
        while i in self.keyorder and self.keyorder[i] != k:
            walker = (walker << 2) + walker + perturb + 1
            i = walker & self.mask
            if i not in self.keyorder:
                return i if freeslot is None else freeslot
            if self.keyorder[i] == k:
                return i
            if freeslot is None and self.keyorder[i] is self.DUMMY:
                freeslot = i
            perturb >>= PERTURB_SHIFT
        return i

    def _resize(self, request):  # type: ignore[no-untyped-def]
        newsize = MINSIZE
        while newsize <= request:
            newsize <<= 1
        self._readd_is_same = None
        self.mask = newsize - 1
        oldkeyorder = copy.copy(self.keyorder)
        self.keyorder = {}
        self.fill = self.size = 0
        for idx in sorted(oldkeyorder.keys()):
            if oldkeyorder[idx] is not self.DUMMY:
                self.add(oldkeyorder[idx])

    def remove(self, key):  # type: ignore[no-untyped-def]
        i = self._get_key_idx(key)
        if i in self.keyorder and self.keyorder[i] is not self.DUMMY:
            self._readd_is_same = None
            self.keyorder[i] = self.DUMMY
            self.size -= 1

    def add(self, key):  # type: ignore[no-untyped-def]
        start_size = self.size
        i = self._get_key_idx(key)
        if i not in self.keyorder:
            self._readd_is_same = None
            self.size += 1
            self.fill += 1
            self.keyorder[i] = key
        else:
            if self.keyorder[i] is self.DUMMY:
                self.size += 1
            if self.keyorder[i] != key:
                self._readd_is_same = None
                self.keyorder[i] = key
        if self.size > start_size and self.fill * 3 >= ((self.mask + 1) * 2):
            self._resize(self.size * (2 if self.size > self._LARGE_DICT_SIZE_THRESHOLD else 4))

    def keys(self):  # type: ignore[no-untyped-def]
        return [self.keyorder[key] for key in sorted(self.keyorder.keys()) if self.keyorder[key] is not self.DUMMY]

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self.keys())

    def merge(self, other):  # type: ignore[no-untyped-def]
        if len(other) == 0 or self is other:
            return
        if ((self.fill + len(other)) * 3) >= ((self.mask + 1) * 2):
            self._resize((self.size + len(other)) * 2)
        for k in other:
            self.add(k)

    def copy(self):  # type: ignore[no-untyped-def]
        new = Py27Keys()
        new.merge(self.keys())
        return new

    def pop(self):  # type: ignore[no-untyped-def]
        if self.keyorder:
            value = self.keys()[0]
            self.remove(value)
            return value
        return None


class Py27Dict(dict):  # type: ignore[type-arg]
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.keylist = Py27Keys()
        self.update(*args, **kwargs)

    def __deepcopy__(self, memo):  # type: ignore[no-untyped-def]
        cls = self.__class__
        result = cls.__new__(cls)
        for k, v in self.__dict__.items():
            setattr(result, k, copy.deepcopy(v, memo))
        for key, value in super().items():
            super(Py27Dict, result).__setitem__(copy.deepcopy(key, memo), copy.deepcopy(value, memo))
        return result

    def __reduce__(self):  # type: ignore[no-untyped-def]
        return super().__reduce__()

    def __setitem__(self, key, value):  # type: ignore[no-untyped-def]
        super().__setitem__(key, value)
        self.keylist.add(key)

    def __delitem__(self, key):  # type: ignore[no-untyped-def]
        super().__delitem__(key)
        self.keylist.remove(key)

    def update(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        for arg in args:
            _arg = arg
            if isinstance(arg, dict):
                self.keylist.merge(arg.keys())
                _arg = arg.items()
            for k, v in _arg:
                self[k] = v
        for k, v in dict(**kwargs).items():
            self[k] = v

    def clear(self) -> None:
        super().clear()
        self.keylist = Py27Keys()

    def copy(self):  # type: ignore[no-untyped-def]
        new = Py27Dict()
        new.keylist = self.keylist.copy()
        for k, v in self.items():
            new[k] = v
        return new

    def pop(self, key, default=None):  # type: ignore[no-untyped-def]
        value = super().pop(key, default)
        self.keylist.remove(key)
        return value

    def popitem(self):  # type: ignore[no-untyped-def]
        if self:
            key = self.keylist.pop()
            value = self[key] if key else None
            del self[key]
            return key, value
        return None

    def __iter__(self):  # type: ignore[no-untyped-def]
        return self.keylist.__iter__()

    def __str__(self) -> str:
        string = "{"
        for i, key in enumerate(self):
            string += ", " if i > 0 else ""
            if isinstance(key, ("".__class__, bytes)):
                string += f"{key.__repr__()}: "
            else:
                string += f"{key}: "
            if isinstance(self[key], ("".__class__, bytes)):
                string += str(self[key].__repr__())
            else:
                string += str(self[key])
        string += "}"
        return string

    def __repr__(self) -> str:
        return self.__str__()

    def keys(self):  # type: ignore[no-untyped-def]
        return self.keylist.keys()

    def values(self):  # type: ignore[no-untyped-def]
        return [self[k] for k in self]

    def items(self):  # type: ignore[no-untyped-def]
        return [(k, self[k]) for k in self]

    def setdefault(self, key, default):  # type: ignore[no-untyped-def]
        if key not in self:
            self[key] = default
        return self[key]


FLAVOR = Flavor(Py27Dict, Py27Keys, atoms=(Py27UniStr, Py27LongInt))


class Paths(CowDict, Py27Dict):  # type: ignore[misc]
    """A CowDict standing for a reference Py27Dict, as aws-sam-translator would define its paths."""

    flavor = FLAVOR


def adopt_paths(doc: Any) -> Any:
    """doc["paths"] as a Paths, when it is an exact Py27Dict."""
    paths = doc["paths"]
    if type(paths) is Py27Dict:
        new = Paths.adopt(paths)
        if new is not paths:
            doc["paths"] = paths = new
    return paths
