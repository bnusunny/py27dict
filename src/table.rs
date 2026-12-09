//! The CPython 2.7 dict key table (`Objects/dictobject.c` of v2.7.18), as the py27hash package and
//! aws-sam-translator's `Py27Keys` emulate it: which slot each key takes, so that iterating the slots in
//! index order gives Python 2.7's key order. Pure Rust; the Python glue is in `keys.rs` and `flavor.rs`.

use std::sync::Arc;

pub const MINSIZE: u64 = 8;
const PERTURB_SHIFT: u32 = 5;
/// Above this many keys a resize doubles the table instead of quadrupling it.
const LARGE_DICT_SIZE_THRESHOLD: usize = 50_000;

/// What the table needs from a key: its Python 2.7 hash, and Python's `==` against another key.
pub trait TableKey {
    fn key_hash(&self) -> u64;
    fn same_key(&self, other: &Self) -> bool;
}

pub enum Slot<K> {
    Empty,
    /// A deleted key (`DUMMY` in Python): a probe walks past it, an insert may reuse it.
    Dummy,
    Key(Arc<K>),
}

impl<K> Clone for Slot<K> {
    fn clone(&self) -> Self {
        match self {
            Slot::Empty => Slot::Empty,
            Slot::Dummy => Slot::Dummy,
            Slot::Key(k) => Slot::Key(Arc::clone(k)),
        }
    }
}

/// One key table: `keyorder` (the slots), `size` (keys), `fill` (keys and dummies) and `mask`.
pub struct Table<K> {
    slots: Vec<Slot<K>>,
    size: usize,
    fill: usize,
    mask: u64,
}

impl<K> Clone for Table<K> {
    fn clone(&self) -> Self {
        Table {
            slots: self.slots.clone(),
            size: self.size,
            fill: self.fill,
            mask: self.mask,
        }
    }
}

impl<K: TableKey> Default for Table<K> {
    fn default() -> Self {
        Self::new()
    }
}

impl<K: TableKey> Table<K> {
    pub fn new() -> Self {
        Self::with_len(MINSIZE)
    }

    fn with_len(n: u64) -> Self {
        Table {
            slots: vec![Slot::Empty; n as usize],
            size: 0,
            fill: 0,
            mask: n - 1,
        }
    }

    /// A table from its parts, slot for slot, or None when they are not a table this algorithm could
    /// have built: the length is not a power of two of at least MINSIZE, a slot is out of range or given
    /// twice, `size`/`fill` do not count the keys and dummies, or the length is far larger than the keys
    /// need (a guard against allocating for a corrupt `mask`).
    pub fn from_parts(
        len: u64,
        entries: Vec<(u64, Option<Arc<K>>)>,
        size: usize,
        fill: usize,
    ) -> Option<Self> {
        if len < MINSIZE || !len.is_power_of_two() || len > 16 * (entries.len() as u64 + MINSIZE) {
            return None;
        }
        let mut t = Self::with_len(len);
        let (mut keys, mut dummies) = (0usize, 0usize);
        for (i, k) in entries {
            if i >= len || !matches!(t.slots[i as usize], Slot::Empty) {
                return None;
            }
            t.slots[i as usize] = match k {
                Some(k) => {
                    keys += 1;
                    Slot::Key(k)
                }
                None => {
                    dummies += 1;
                    Slot::Dummy
                }
            };
        }
        if keys != size || keys + dummies != fill {
            return None;
        }
        t.size = size;
        t.fill = fill;
        Some(t)
    }

    pub fn size(&self) -> usize {
        self.size
    }

    pub fn fill(&self) -> usize {
        self.fill
    }

    pub fn mask(&self) -> u64 {
        self.mask
    }

    /// Every slot that is not empty, in index order: `(index, Some(key))` or `(index, None)` for a dummy.
    pub fn entries(&self) -> impl Iterator<Item = (usize, Option<&Arc<K>>)> {
        self.slots.iter().enumerate().filter_map(|(i, s)| match s {
            Slot::Empty => None,
            Slot::Dummy => Some((i, None)),
            Slot::Key(k) => Some((i, Some(k))),
        })
    }

    fn used(&self, i: u64) -> bool {
        !matches!(self.slots[i as usize], Slot::Empty)
    }

    fn slot_is(&self, i: u64, key: &K) -> bool {
        matches!(&self.slots[i as usize], Slot::Key(k) if k.same_key(key))
    }

    /// `_get_key_idx`: the slot that holds `key`, or the one an insert of it would take.
    fn get_key_idx(&self, key: &K) -> u64 {
        let h = key.key_hash();
        let mut i = h & self.mask;
        if !self.used(i) || self.slot_is(i, key) {
            return i;
        }
        let mut freeslot = matches!(self.slots[i as usize], Slot::Dummy).then_some(i);
        // Python's walker is an unbounded int, but `& mask` keeps only low bits, which wrapping
        // arithmetic computes exactly.
        let mut walker = i;
        let mut perturb = h;
        while self.used(i) && !self.slot_is(i, key) {
            walker = (walker << 2)
                .wrapping_add(walker)
                .wrapping_add(perturb)
                .wrapping_add(1);
            i = walker & self.mask;
            match &self.slots[i as usize] {
                Slot::Empty => return freeslot.unwrap_or(i),
                Slot::Key(k) if k.same_key(key) => return i,
                Slot::Dummy if freeslot.is_none() => freeslot = Some(i),
                _ => {}
            }
            perturb >>= PERTURB_SHIFT;
        }
        i
    }

    /// `_resize`: a table of the smallest power of two above `request`, keys re-added in slot order.
    fn resize(&mut self, request: usize) {
        let mut newsize = MINSIZE;
        while newsize <= request as u64 {
            newsize <<= 1;
        }
        let old = std::mem::replace(self, Table::with_len(newsize));
        for slot in old.slots {
            if let Slot::Key(k) = slot {
                self.add(k);
            }
        }
    }

    /// `add`: an equal key already there stays (Python keeps the first key object).
    pub fn add(&mut self, key: Arc<K>) {
        let start_size = self.size;
        let i = self.get_key_idx(&key) as usize;
        match &self.slots[i] {
            Slot::Empty => {
                self.size += 1;
                self.fill += 1;
                self.slots[i] = Slot::Key(key);
            }
            Slot::Dummy => {
                self.size += 1;
                self.slots[i] = Slot::Key(key);
            }
            Slot::Key(_) => {}
        }
        if self.size > start_size && self.fill * 3 >= ((self.mask + 1) * 2) as usize {
            let factor = if self.size > LARGE_DICT_SIZE_THRESHOLD {
                2
            } else {
                4
            };
            self.resize(self.size * factor);
        }
    }

    /// `remove`: the key's slot becomes a dummy. Returns whether the key was there.
    pub fn remove(&mut self, key: &K) -> bool {
        let i = self.get_key_idx(key) as usize;
        if matches!(self.slots[i], Slot::Key(_)) {
            self.slots[i] = Slot::Dummy;
            self.size -= 1;
            true
        } else {
            false
        }
    }

    pub fn contains(&self, key: &K) -> bool {
        self.slot_is(self.get_key_idx(key), key)
    }

    /// The keys in Python 2.7 order (slot order).
    pub fn keys(&self) -> impl Iterator<Item = &Arc<K>> {
        self.slots.iter().filter_map(|s| match s {
            Slot::Key(k) => Some(k),
            _ => None,
        })
    }

    /// `merge(other)` (PyDict_Merge's presize, then `add` of each key in order).
    pub fn merge(&mut self, other: Vec<Arc<K>>) {
        if other.is_empty() {
            return;
        }
        if (self.fill + other.len()) * 3 >= ((self.mask + 1) * 2) as usize {
            self.resize((self.size + other.len()) * 2);
        }
        for k in other {
            self.add(k);
        }
    }

    /// What `Py27Keys.__deepcopy__` builds: a new table with the keys added one by one in this table's
    /// order. It can differ from this table (a re-add drops dummies, and may reorder colliding keys).
    pub fn readd(&self) -> Table<K> {
        let mut t = Table::new();
        for k in self.keys() {
            t.add(Arc::clone(k));
        }
        t
    }

    /// The same table slot for slot (keys by `==`, and dummies), with the same size, fill and mask.
    pub fn same(&self, o: &Table<K>) -> bool {
        self.size == o.size
            && self.fill == o.fill
            && self.mask == o.mask
            && self.slots.iter().zip(&o.slots).all(|(a, b)| match (a, b) {
                (Slot::Empty, Slot::Empty) | (Slot::Dummy, Slot::Dummy) => true,
                (Slot::Key(x), Slot::Key(y)) => x.same_key(y),
                _ => false,
            })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hash::str_hash;

    struct S(String);

    impl TableKey for S {
        fn key_hash(&self) -> u64 {
            str_hash(&self.0)
        }
        fn same_key(&self, other: &Self) -> bool {
            self.0 == other.0
        }
    }

    fn k(s: &str) -> Arc<S> {
        Arc::new(S(s.to_owned()))
    }

    fn layout(t: &Table<S>) -> Vec<(usize, Option<String>)> {
        t.entries()
            .map(|(i, k)| (i, k.map(|k| k.0.clone())))
            .collect()
    }

    fn some(i: usize, s: &str) -> (usize, Option<String>) {
        (i, Some(s.to_owned()))
    }

    const AUTH: [&str; 5] = [
        "x-amazon-apigateway-authtype",
        "type",
        "name",
        "x-amazon-apigateway-authorizer",
        "in",
    ];

    // The expected layouts below were computed with aws-sam-translator's Py27Keys.

    #[test]
    fn colliding_keys_take_python_27_slots() {
        let mut t = Table::new();
        for s in AUTH {
            t.add(k(s));
        }
        assert_eq!(
            layout(&t),
            vec![
                some(3, "in"),
                some(4, "type"),
                some(5, "name"),
                some(6, "x-amazon-apigateway-authorizer"),
                some(7, "x-amazon-apigateway-authtype"),
            ]
        );
        assert_eq!((t.size(), t.fill(), t.mask()), (5, 5, 7));
    }

    #[test]
    fn remove_leaves_dummies_and_a_readd_reorders() {
        let mut t = Table::new();
        for s in AUTH {
            t.add(k(s));
        }
        assert!(t.remove(&S("type".into())));
        assert!(t.remove(&S("name".into())));
        assert!(!t.remove(&S("name".into())));
        assert_eq!(
            layout(&t),
            vec![
                some(3, "in"),
                (4, None),
                (5, None),
                some(6, "x-amazon-apigateway-authorizer"),
                some(7, "x-amazon-apigateway-authtype"),
            ]
        );
        assert_eq!((t.size(), t.fill(), t.mask()), (3, 5, 7));
        let r = t.readd();
        assert_eq!(
            layout(&r),
            vec![
                some(3, "x-amazon-apigateway-authtype"),
                some(6, "x-amazon-apigateway-authorizer"),
                some(7, "in"),
            ]
        );
        assert_eq!((r.size(), r.fill(), r.mask()), (3, 3, 7));
        assert!(!r.same(&t));
        assert!(r.readd().same(&r.readd()));
    }

    #[test]
    fn a_dummy_slot_is_reused() {
        let mut t = Table::new();
        for s in AUTH {
            t.add(k(s));
        }
        t.remove(&S("type".into()));
        t.add(k("type"));
        assert_eq!((t.size(), t.fill()), (5, 5));
        assert!(t.contains(&S("type".into())));
    }

    #[test]
    fn a_thousand_keys_resize_like_python() {
        let mut t = Table::new();
        for i in 0..1000 {
            t.add(k(&format!("/p{i}")));
        }
        let first: Vec<String> = t.keys().take(5).map(|k| k.0.clone()).collect();
        assert_eq!(first, ["/p451", "/p450", "/p453", "/p452", "/p455"]);
        assert_eq!((t.size(), t.fill(), t.mask()), (1000, 1000, 2047));
        let r = t.readd();
        let first: Vec<String> = r.keys().take(5).map(|k| k.0.clone()).collect();
        assert_eq!(first, ["/p451", "/p450", "/p453", "/p452", "/p455"]);
        assert!(!r.same(&t)); // Python: the re-add's keyorder differs at this size
    }

    #[test]
    fn an_equal_key_keeps_the_first_object() {
        let mut t = Table::new();
        let a = k("a");
        t.add(Arc::clone(&a));
        t.add(k("a"));
        assert_eq!(t.size(), 1);
        assert!(Arc::ptr_eq(t.keys().next().unwrap(), &a));
    }

    #[test]
    fn merge_presizes() {
        let mut t: Table<S> = Table::new();
        t.merge((0..6).map(|i| k(&format!("k{i}"))).collect());
        // (0 + 6) * 3 >= 16: resized to (0 + 6) * 2 = 12, so 16 slots, before the adds
        assert_eq!((t.size(), t.mask()), (6, 15));
        t.merge(Vec::new());
        assert_eq!(t.size(), 6);
    }

    #[test]
    fn from_parts_refuses_what_no_table_holds() {
        let ok = Table::<S>::from_parts(8, vec![(3, Some(k("a"))), (4, None)], 1, 2);
        assert!(ok.is_some());
        assert!(Table::<S>::from_parts(6, vec![], 0, 0).is_none()); // not a power of two
        assert!(Table::<S>::from_parts(8, vec![(8, Some(k("a")))], 1, 1).is_none()); // out of range
        assert!(Table::<S>::from_parts(8, vec![(3, Some(k("a")))], 1, 2).is_none()); // fill
        assert!(Table::<S>::from_parts(8, vec![(3, Some(k("a"))), (3, None)], 1, 2).is_none());
        assert!(Table::<S>::from_parts(1 << 40, vec![], 0, 0).is_none()); // far too large
    }
}
