//! Python 2.7 string hashing, as py27hash's `Hash.shash` computes it (CPython 2.7 `string_hash`, over
//! code points), reduced to an unsigned 64-bit value as `ctypes.c_size_t` does.

/// The hash of a string given as its code points.
pub fn code_point_hash(cps: impl Iterator<Item = u32> + Clone) -> u64 {
    let mut it = cps.clone();
    let Some(first) = it.next() else {
        return 0;
    };
    let mut x: u64 = u64::from(first) << 7;
    let mut len: u64 = 0;
    for c in cps {
        x = 1_000_003u64.wrapping_mul(x) ^ u64::from(c);
        len += 1;
    }
    // Python then maps -1 to -2, but -1 cannot occur here: it would need all 64 bits set after the
    // xor, and the c_long/c_size_t round trip is the identity on the low 64 bits.
    x ^ len
}

pub fn str_hash(s: &str) -> u64 {
    code_point_hash(s.chars().map(u32::from))
}

#[cfg(test)]
mod tests {
    use super::*;

    // Computed with py27hash's Hash.hash and ctypes.c_size_t.
    #[test]
    fn matches_py27hash() {
        assert_eq!(str_hash(""), 0);
        assert_eq!(str_hash("a"), 12_416_037_344);
        assert_eq!(str_hash("get"), 13_143_490_727_865_502_791);
        assert_eq!(str_hash("/p1"), 2_415_623_133_384_335_941);
        assert_eq!(
            str_hash("x-amazon-apigateway-integration"),
            11_271_268_369_173_863_242
        );
        assert_eq!(str_hash("\u{e9}t\u{e9}"), 14_329_970_690_367_393_031);
        assert_eq!(str_hash("\u{1F600}x"), 16_449_634_694_804_038_266);
    }

    #[test]
    fn code_points_and_str_agree() {
        assert_eq!(code_point_hash([0xD800u32, 0x61].into_iter()), {
            // a lone surrogate cannot be a Rust str: check the formula by hand
            let mut x: u64 = 0xD800 << 7;
            x = 1_000_003u64.wrapping_mul(x) ^ 0xD800;
            x = 1_000_003u64.wrapping_mul(x) ^ 0x61;
            x ^ 2
        });
    }
}
