"""py27dict: Python 2.7 dict key order for Python 3, natively.

- `KeyTable`: CPython 2.7's dict key table, with py27hash's hashing of str and int keys.
- `Flavor`: the types of one Python 2.7 dict implementation (dict type, key-table type, atom types),
  registered once; `Flavor.deepcopy` is a native `copy.deepcopy` for them.
- `CowDict`: a dict level whose items are shared copy-on-write between deep copies.
- `py27_hash`: the Python 2.7 hash of a str or int key.

See the README for the guarantees and the known gaps.
"""

from py27dict import _cow
from py27dict._cow import CowDict, Lazy, storage_repr
from py27dict._native import Flavor, KeyTable, py27_hash

__version__ = "0.1.0"
__all__ = ["CowDict", "Flavor", "KeyTable", "Lazy", "__version__", "py27_hash", "storage_repr"]


def __getattr__(name: str) -> Lazy:
    # `py27dict.LAZY` (and `from py27dict import LAZY`), outside the module's dict and __all__ (PEP 562), so
    # that pydoc, help(), dir(), inspect.getmembers() and isinstance() scans of the globals never meet it.
    if name == "LAZY":
        return _cow._Placeholder.LAZY
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
