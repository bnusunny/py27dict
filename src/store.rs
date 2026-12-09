//! `Store`: the native half of one `CowDict` (python/py27dict/_cow.py): its Python 2.7 key table, its
//! frozen items, shared copy-on-write between copies, and which of them a check must still see.

use std::collections::HashSet;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use pyo3::exceptions::{PyKeyError, PyRuntimeError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
use rustc_hash::FxHashMap;

use crate::flavor::{bump, Flavor};
use crate::keys::{Key, KeyId};
use crate::node::{Freeze, Node};
use crate::table::Table;

const UNKNOWN: u8 = 0;
const STABLE: u8 = 1;
const UNSTABLE: u8 = 2;

/// Verdict bits, kept in the low bits of a predicate's address (objects are at least 8-byte aligned).
const PASS: usize = 1;
const FAIL: usize = 2;
const VERDICT_BITS: usize = 3;

/// A frozen item, and the cached answer of the last predicate `keys_to_check` asked about it.
struct Entry {
    node: Node,
    /// That predicate's address with the verdict in the low bits (0: none), one atomic word, so the
    /// copy loop can read it without a lock.
    verdict: AtomicUsize,
    /// The predicate itself, kept alive so its address stays its identity while `verdict` names it.
    predicate: Mutex<Option<Py<PyAny>>>,
}

impl Entry {
    fn new(node: Node) -> Self {
        Entry {
            node,
            verdict: AtomicUsize::new(0),
            predicate: Mutex::new(None),
        }
    }

    /// The cached verdict for the predicate at `addr`, if any.
    fn cached(&self, addr: usize) -> Option<bool> {
        let w = self.verdict.load(Ordering::Acquire);
        (w & !VERDICT_BITS == addr && w & VERDICT_BITS != 0).then_some(w & VERDICT_BITS == PASS)
    }

    fn set(&self, predicate: &Bound<'_, PyAny>, pass: bool) -> PyResult<()> {
        let keep = predicate.clone().unbind();
        let mut slot = self
            .predicate
            .lock()
            .map_err(|_| PyRuntimeError::new_err("poisoned"))?;
        // The word first, then the object: the predicate the old word named stays alive until the
        // word no longer names it.
        let addr = predicate.as_ptr() as usize;
        self.verdict
            .store(addr | if pass { PASS } else { FAIL }, Ordering::Release);
        let _old = slot.replace(keep);
        Ok(())
    }

    /// A new entry for a deep copy of this item, keeping its verdict (a predicate must not depend on
    /// what a re-add changes: the slots of colliding keys).
    fn rederive(&self, py: Python<'_>) -> PyResult<Entry> {
        let slot = self
            .predicate
            .lock()
            .map_err(|_| PyRuntimeError::new_err("poisoned"))?;
        Ok(Entry {
            node: self.node.deepcopy(py),
            verdict: AtomicUsize::new(self.verdict.load(Ordering::Acquire)),
            predicate: Mutex::new(slot.as_ref().map(|p| p.clone_ref(py))),
        })
    }
}

type Frozen = FxHashMap<KeyId, Arc<Entry>>;

#[pyclass(module = "py27dict._native")]
pub struct Store {
    flavor: Py<Flavor>,
    table: Table<Key>,
    /// Whether `table.readd()` gives `table` back (UNKNOWN after every change).
    table_stable: u8,
    /// May hold stale entries for keys read, written or removed since they were frozen: `CowDict` only
    /// asks for keys whose storage value is the placeholder.
    frozen: Arc<Frozen>,
    /// Whether every node in `frozen` is stable.
    all_stable: u8,
    /// The frozen keys whose item is not known to pass `predicate`: what `keys_to_check` must still ask
    /// about or report. Shared by copies; may hold keys read, written or removed since (skipped).
    pending: Arc<Vec<Arc<Key>>>,
    /// The predicate of the last `keys_to_check`, which `pending` is relative to.
    predicate: Option<Py<PyAny>>,
}

impl Store {
    fn empty(flavor: Py<Flavor>, table: Table<Key>) -> Self {
        Store {
            flavor,
            table,
            table_stable: UNKNOWN,
            frozen: Arc::new(Frozen::default()),
            all_stable: STABLE,
            pending: Arc::new(Vec::new()),
            predicate: None,
        }
    }

    fn predicate_addr(&self) -> usize {
        self.predicate.as_ref().map_or(0, |p| p.as_ptr() as usize)
    }

    /// `predicate(item)` for the frozen item `e`, on fresh objects (which are then dropped: the item
    /// stays frozen). Cached on the item, which every copy that has not read it shares.
    fn verdict_of(
        &self,
        py: Python<'_>,
        e: &Entry,
        predicate: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        if let Some(v) = e.cached(predicate.as_ptr() as usize) {
            return Ok(v);
        }
        let f = self.flavor.get();
        bump(&f.counters.check_reads, 1);
        let item = e.node.materialize(py, f)?;
        bump(&f.counters.checks, 1);
        let v = predicate.call1((item,))?.is_truthy()?;
        e.set(predicate, v)?;
        Ok(v)
    }

    fn key(&self, key: &Bound<'_, PyAny>) -> PyResult<Arc<Key>> {
        self.flavor.get().atom_key(key)?.ok_or_else(|| {
            PyTypeError::new_err(format!(
                "CowDict keys must be str or int (or an atom subclass of them), not {}",
                key.get_type()
                    .qualname()
                    .map_or_else(|_| "?".to_owned(), |q| q.to_string())
            ))
        })
    }

    fn entry(&self, key: &Bound<'_, PyAny>) -> PyResult<&Arc<Entry>> {
        let k = self.key(key)?;
        self.frozen
            .get(&k.id)
            .ok_or_else(|| PyKeyError::new_err(key.clone().unbind()))
    }
}

#[pymethods]
impl Store {
    #[new]
    fn new(flavor: Py<Flavor>) -> Self {
        Store::empty(flavor, Table::new())
    }

    /// A store with the exact table of `keys` (a `keys_type` object) and no frozen items; None when a key
    /// is not an atom str/int.
    #[staticmethod]
    fn from_keys(flavor: Bound<'_, Flavor>, keys: &Bound<'_, PyAny>) -> PyResult<Option<Self>> {
        let t = flavor.get().read_keys(keys)?;
        Ok(t.map(|t| Store::empty(flavor.unbind(), t)))
    }

    fn add(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        let k = self.key(key)?;
        self.table.add(k);
        self.table_stable = UNKNOWN;
        Ok(())
    }

    /// Removes `key` from the table (a key that is not there changes nothing).
    fn remove(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Some(k) = self.flavor.get().atom_key(key)? {
            if self.table.remove(&k) {
                self.table_stable = UNKNOWN;
            }
        }
        Ok(())
    }

    /// `merge(keys)` of the table (every key is checked before the table changes).
    fn merge(&mut self, keys: &Bound<'_, PyAny>) -> PyResult<()> {
        let mut ks = Vec::new();
        for k in keys.try_iter()? {
            ks.push(self.key(&k?)?);
        }
        if !ks.is_empty() {
            self.table.merge(ks);
            self.table_stable = UNKNOWN;
        }
        Ok(())
    }

    /// The keys in Python 2.7 order.
    fn order<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.table.keys().map(|k| k.obj.bind(py)))
    }

    /// A new `keys_type` object with this table.
    fn keylist<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.flavor.get().make_keys(py, &self.table)
    }

    /// Fresh objects for the frozen item at `key`, for a read.
    fn materialize<'py>(&self, key: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let f = self.flavor.get();
        let e = self.entry(key)?;
        bump(&f.counters.reads, 1);
        e.node.materialize(key.py(), f)
    }

    /// The keys, in Python 2.7 order, whose item a check must still see: every key in `mat` (the items
    /// read or written since the last copy), and every frozen item `predicate` refuses. Only the frozen
    /// items not known to pass are asked about (each once per predicate object: the verdict is cached on
    /// the item); a new predicate object asks about every frozen item.
    fn keys_to_check<'py>(
        &mut self,
        py: Python<'py>,
        predicate: &Bound<'py, PyAny>,
        mat: &Bound<'py, PySet>,
    ) -> PyResult<Bound<'py, PyList>> {
        let candidates: Vec<Arc<Key>> = if self.predicate_addr() == predicate.as_ptr() as usize {
            self.pending.iter().cloned().collect()
        } else {
            self.table.keys().cloned().collect()
        };
        let mut failing: Vec<Arc<Key>> = Vec::new();
        for k in candidates {
            if !self.table.contains(&k) || mat.contains(k.obj.bind(py))? {
                continue; // removed, or read/written: reported through `mat`
            }
            let Some(e) = self.frozen.get(&k.id) else {
                continue;
            };
            let e = Arc::clone(e);
            if !self.verdict_of(py, &e, predicate)? {
                failing.push(k);
            }
        }
        self.predicate = Some(predicate.clone().unbind());
        let out = PyList::empty(py);
        if !failing.is_empty() || !mat.is_empty() {
            let fail_ids: HashSet<&KeyId> = failing.iter().map(|k| &k.id).collect();
            for k in self.table.keys() {
                if fail_ids.contains(&k.id) || mat.contains(k.obj.bind(py))? {
                    out.append(k.obj.bind(py))?;
                }
            }
        }
        self.pending = Arc::new(failing);
        Ok(out)
    }

    /// The store of a deep copy of the `CowDict`. `materialized` is the list of (key, value) pairs whose
    /// storage value is a real object (read or written since the last copy): each is frozen; every other
    /// live key keeps its frozen item. None when the materialized values share a plain container or
    /// `dict_type` object with each other or with `memo` (the caller then deep-copies the whole mapping).
    fn deepcopy<'py>(
        &mut self,
        py: Python<'py>,
        materialized: &Bound<'py, PyList>,
        memo: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Store>> {
        let f = self.flavor.get();
        bump(&f.counters.copies, 1);
        let table = match self.table_stable {
            STABLE => self.table.clone(),
            UNSTABLE => self.table.readd(),
            _ => {
                let r = self.table.readd();
                self.table_stable = if r.same(&self.table) {
                    STABLE
                } else {
                    UNSTABLE
                };
                r
            }
        };
        if self.all_stable == UNKNOWN {
            let s = self.frozen.values().all(|e| e.node.stable());
            self.all_stable = if s { STABLE } else { UNSTABLE };
        }
        let predicate = self.predicate.as_ref().map(|p| p.clone_ref(py));
        if materialized.is_empty() && self.all_stable == STABLE {
            bump(&f.counters.shared_copies, 1);
            return Ok(Some(Store {
                flavor: self.flavor.clone_ref(py),
                table,
                table_stable: self.table_stable,
                frozen: Arc::clone(&self.frozen),
                all_stable: STABLE,
                pending: Arc::clone(&self.pending),
                predicate,
            }));
        }
        let mut fresh: FxHashMap<KeyId, Bound<'py, PyAny>> = FxHashMap::default();
        for pair in materialized.iter() {
            let (k, v): (Bound<'py, PyAny>, Bound<'py, PyAny>) = pair.extract()?;
            fresh.insert(self.key(&k)?.id.clone(), v);
        }
        let mut fz = Freeze {
            flavor: f,
            seen: HashSet::new(),
            memo: memo.cast::<PyDict>().ok().cloned(),
        };
        let mut out = Frozen::default();
        out.reserve(self.table.size());
        let (mut all, mut frozen, mut rederived) = (true, 0u64, 0u64);
        // The copy's pending list, in the same pass: new items, and kept items not known to pass. With no
        // predicate yet it stays empty: the first keys_to_check asks about every item anyway.
        let addr = self.predicate_addr();
        let mut pending = Vec::new();
        // Only the live keys: this also drops stale entries.
        for k in self.table.keys() {
            let entry = match fresh.get(&k.id) {
                Some(v) => match fz.freeze(v, 0)? {
                    Some(n) => {
                        frozen += 1;
                        Arc::new(Entry::new(n))
                    }
                    None => {
                        bump(&f.counters.fallbacks, 1);
                        return Ok(None);
                    }
                },
                None => match self.frozen.get(&k.id) {
                    Some(e) if e.node.stable() => Arc::clone(e),
                    Some(e) => {
                        rederived += 1;
                        Arc::new(e.rederive(py)?)
                    }
                    None => {
                        return Err(PyRuntimeError::new_err(format!(
                            "CowDict: no value for {}",
                            k.obj.bind(py).repr()?
                        )))
                    }
                },
            };
            all &= entry.node.stable();
            if addr != 0 && entry.cached(addr) != Some(true) {
                pending.push(Arc::clone(k));
            }
            out.insert(k.id.clone(), entry);
        }
        bump(&f.counters.frozen, frozen);
        bump(&f.counters.rederived, rederived);
        Ok(Some(Store {
            flavor: self.flavor.clone_ref(py),
            table,
            table_stable: self.table_stable,
            frozen: Arc::new(out),
            all_stable: if all { STABLE } else { UNSTABLE },
            pending: Arc::new(pending),
            predicate,
        }))
    }

    /// An id of the frozen item at `key` (the same in two stores when they share it), or None. For tests.
    fn entry_id(&self, key: &Bound<'_, PyAny>) -> PyResult<Option<usize>> {
        let k = self.key(key)?;
        Ok(self.frozen.get(&k.id).map(|e| Arc::as_ptr(e) as usize))
    }
}
