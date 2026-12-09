//! Frozen values: what `copy.deepcopy` of a value would build, kept natively and shared between copies
//! (`Arc`), and built into fresh Python objects only when read.

use std::collections::HashSet;
use std::sync::atomic::{AtomicU8, Ordering::Relaxed};
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::flavor::{is_exact_dict, is_exact_list, set_storage, Flavor, MAX_DEPTH};
use crate::keys::Key;
use crate::table::Table;

const UNKNOWN: u8 = 0;
const STABLE: u8 = 1;
const UNSTABLE: u8 = 2;

pub struct DictNode {
    /// In storage order (a `dict_type` iterates by `table`, a plain dict by this order).
    items: Vec<(Py<PyAny>, Node)>,
    /// `Some` for a `dict_type` object: its table as the deep copy re-added it.
    table: Option<Table<Key>>,
    /// Whether a deep copy of this node gives this very node (sam-rs pyval.rs's cache). Nodes never
    /// change once built, so it is computed at most once.
    stable: AtomicU8,
}

pub struct ListNode {
    items: Vec<Node>,
    stable: AtomicU8,
}

pub enum Node {
    /// A leaf `copy.deepcopy` returns as it is.
    Atom(Py<PyAny>),
    List(Arc<ListNode>),
    Dict(Arc<DictNode>),
    /// Anything else: a private `copy.deepcopy` of it, deep-copied again on every read (known gaps G2,
    /// G3 in the README).
    Opaque(Py<PyAny>),
}

fn cached(flag: &AtomicU8, compute: impl FnOnce() -> bool) -> bool {
    match flag.load(Relaxed) {
        STABLE => true,
        UNSTABLE => false,
        _ => {
            let s = compute();
            flag.store(if s { STABLE } else { UNSTABLE }, Relaxed);
            s
        }
    }
}

impl Node {
    pub fn clone_ref(&self, py: Python<'_>) -> Node {
        match self {
            Node::Atom(o) => Node::Atom(o.clone_ref(py)),
            Node::Opaque(o) => Node::Opaque(o.clone_ref(py)),
            Node::List(l) => Node::List(Arc::clone(l)),
            Node::Dict(d) => Node::Dict(Arc::clone(d)),
        }
    }

    /// Whether a deep copy of the object this node stands for is again this node (every key table under
    /// it re-adds to itself).
    pub fn stable(&self) -> bool {
        match self {
            Node::Atom(_) | Node::Opaque(_) => true,
            Node::List(l) => cached(&l.stable, || l.items.iter().all(Node::stable)),
            Node::Dict(d) => cached(&d.stable, || {
                d.table.as_ref().is_none_or(|t| t.readd().same(t))
                    && d.items.iter().all(|(_, v)| v.stable())
            }),
        }
    }

    /// The node of a deep copy of this node's object: itself when stable.
    pub fn deepcopy(&self, py: Python<'_>) -> Node {
        if self.stable() {
            return self.clone_ref(py);
        }
        match self {
            Node::List(l) => Node::List(Arc::new(ListNode {
                items: l.items.iter().map(|x| x.deepcopy(py)).collect(),
                stable: AtomicU8::new(UNKNOWN),
            })),
            Node::Dict(d) => Node::Dict(Arc::new(DictNode {
                items: d
                    .items
                    .iter()
                    .map(|(k, v)| (k.clone_ref(py), v.deepcopy(py)))
                    .collect(),
                table: d.table.as_ref().map(Table::readd),
                stable: AtomicU8::new(UNKNOWN),
            })),
            other => other.clone_ref(py),
        }
    }

    /// Fresh Python objects for this node: what `copy.deepcopy` of the frozen value builds.
    pub fn materialize<'py>(&self, py: Python<'py>, f: &Flavor) -> PyResult<Bound<'py, PyAny>> {
        match self {
            Node::Atom(o) => Ok(o.bind(py).clone()),
            Node::Opaque(o) => f.py_deepcopy(o.bind(py), None),
            Node::List(l) => {
                let items = l
                    .items
                    .iter()
                    .map(|x| x.materialize(py, f))
                    .collect::<PyResult<Vec<_>>>()?;
                Ok(PyList::new(py, items)?.into_any())
            }
            Node::Dict(d) => {
                let obj = match &d.table {
                    None => PyDict::new(py).into_any(),
                    Some(_) => {
                        let cls = f.dict_type(py);
                        cls.call_method1(pyo3::intern!(py, "__new__"), (cls,))?
                    }
                };
                if let Some(t) = &d.table {
                    obj.setattr(f.keys_attr(py), f.make_keys(py, t)?)?;
                }
                for (k, v) in &d.items {
                    let v = v.materialize(py, f)?;
                    set_storage(&obj, k.bind(py), &v)?;
                }
                Ok(obj)
            }
        }
    }
}

/// One `copy.deepcopy(items, memo)`, frozen. A method returns `Ok(None)` when the result would not be
/// what a deep copy gives: a plain dict, list or `dict_type` object is reached twice (a deep copy keeps
/// it shared, frozen nodes cannot), or is already in `memo` (copied before, elsewhere in the document),
/// or the value nests deeper than MAX_DEPTH. The caller then deep-copies the whole mapping.
pub struct Freeze<'a, 'py> {
    pub flavor: &'a Flavor,
    pub seen: HashSet<usize>,
    pub memo: Option<Bound<'py, PyDict>>,
}

impl<'py> Freeze<'_, 'py> {
    fn first_visit(&mut self, o: &Bound<'py, PyAny>) -> PyResult<bool> {
        let id = o.as_ptr() as usize;
        if !self.seen.insert(id) {
            return Ok(false);
        }
        match &self.memo {
            Some(m) => Ok(!m.contains(id)?),
            None => Ok(true),
        }
    }

    fn opaque(&self, o: &Bound<'py, PyAny>) -> PyResult<Option<Node>> {
        let c = self.flavor.py_deepcopy(o, None)?;
        Ok(Some(Node::Opaque(c.unbind())))
    }

    pub fn freeze(&mut self, o: &Bound<'py, PyAny>, depth: u32) -> PyResult<Option<Node>> {
        let f = self.flavor;
        if f.is_atom(o) {
            return Ok(Some(Node::Atom(o.clone().unbind())));
        }
        if depth >= MAX_DEPTH {
            return Ok(None);
        }
        if is_exact_list(o) {
            if !self.first_visit(o)? {
                return Ok(None);
            }
            let mut items = Vec::new();
            for x in o.cast::<PyList>()?.iter() {
                match self.freeze(&x, depth + 1)? {
                    Some(n) => items.push(n),
                    None => return Ok(None),
                }
            }
            return Ok(Some(Node::List(Arc::new(ListNode {
                items,
                stable: AtomicU8::new(UNKNOWN),
            }))));
        }
        let plain = is_exact_dict(o);
        if !plain && !f.is_dict_type(o) {
            return self.opaque(o);
        }
        // A dict_type object too (the c50212b1 fix): copy.deepcopy memoizes what its __deepcopy__
        // returns, so one reached twice stays shared in a deep copy, as a plain dict or list does.
        if !self.first_visit(o)? {
            return Ok(None);
        }
        let table = if plain {
            None
        } else {
            match f.table_of(o)? {
                Some(t) => Some(t.readd()),
                None => return self.opaque(o),
            }
        };
        let d = o.cast::<PyDict>()?;
        let mut items = Vec::with_capacity(d.len());
        // PyDict_Next: the storage in storage order, as both deep copies read it.
        for (k, v) in d.iter() {
            if !f.is_atom(&k) {
                return self.opaque(o);
            }
            match self.freeze(&v, depth + 1)? {
                Some(n) => items.push((k.unbind(), n)),
                None => return Ok(None),
            }
        }
        Ok(Some(Node::Dict(Arc::new(DictNode {
            items,
            table,
            stable: AtomicU8::new(UNKNOWN),
        }))))
    }
}
