use super::MediaError;

pub fn string_hash(s: &str) -> i32 {
    s.encode_utf16()
        .fold(0i32, |h, u| h.wrapping_mul(31).wrapping_add(i32::from(u)))
}

pub fn hash_order<T: PartialEq + Clone>(
    items: &[T],
    hash: impl Fn(&T) -> i32,
) -> Result<Vec<T>, MediaError> {
    let mut cap = 16usize;
    let mut out: Vec<T> = Vec::new();
    for k in items {
        if !out.contains(k) {
            out.push(k.clone());
            if out.len() > cap * 3 / 4 {
                cap *= 2;
            }
        }
    }
    let bucket = |k: &T| {
        let h = hash(k) as u32;
        ((h ^ (h >> 16)) as usize) & (cap - 1)
    };
    let mut counts = vec![0usize; cap];
    for k in &out {
        counts[bucket(k)] += 1;
    }
    if counts.iter().any(|&n| n >= 8) {
        return Err(MediaError::Invalid(
            "HashMap bucket with 8 or more entries: iteration order not modelled".into(),
        ));
    }
    let mut keyed: Vec<(usize, usize, T)> = out
        .into_iter()
        .enumerate()
        .map(|(i, k)| (bucket(&k), i, k))
        .collect();
    keyed.sort_by_key(|&(b, i, _)| (b, i));
    Ok(keyed.into_iter().map(|(_, _, k)| k).collect())
}

pub fn hashmap_order<S: AsRef<str> + PartialEq + Clone>(keys: &[S]) -> Result<Vec<S>, MediaError> {
    hash_order(keys, |k| string_hash(k.as_ref()))
}

#[derive(Debug, Clone, PartialEq)]
pub enum ListItem<'a> {
    Bool(bool),
    Str(&'a str),
    Int(i32),
    Null,
}

pub fn list_hash(values: &[ListItem<'_>]) -> i32 {
    values.iter().fold(1i32, |h, v| {
        let e = match v {
            ListItem::Bool(true) => 1231,
            ListItem::Bool(false) => 1237,
            ListItem::Str(s) => string_hash(s),
            ListItem::Int(i) => *i,
            ListItem::Null => 0,
        };
        h.wrapping_mul(31).wrapping_add(e)
    })
}

pub fn json_string(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' | '\\' | '/' => {
                out.push('\\');
                out.push(ch);
            }
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\u{c}' => out.push_str("\\f"),
            c if c <= '\u{1f}' || c == '\u{2028}' || c == '\u{2029}' => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub fn json_object<K: AsRef<str>, V: AsRef<str>>(pairs: &[(K, V)]) -> String {
    let body: Vec<String> = pairs
        .iter()
        .map(|(k, v)| format!("{}:{}", json_string(k.as_ref()), json_string(v.as_ref())))
        .collect();
    format!("{{{}}}", body.join(","))
}

pub fn split<'a>(s: &'a str, sep: &str) -> Vec<&'a str> {
    let mut parts: Vec<&str> = s.split(sep).collect();
    while parts.last() == Some(&"") {
        parts.pop();
    }
    parts
}

pub fn parse_int(s: &str) -> Option<i32> {
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse().ok()
}

pub fn parse_double(s: &str) -> Option<f64> {
    let t = s.trim();
    let unsigned = t.strip_prefix(['+', '-']).unwrap_or(t);
    let negative = t.starts_with('-');
    match unsigned {
        "NaN" => return Some(f64::NAN),
        "Infinity" => {
            return Some(if negative {
                f64::NEG_INFINITY
            } else {
                f64::INFINITY
            })
        }
        _ => {}
    }
    let body = unsigned
        .strip_suffix(['f', 'F', 'd', 'D'])
        .unwrap_or(unsigned);
    let (mantissa, exponent) = match body.find(['e', 'E']) {
        Some(i) => (&body[..i], Some(&body[i + 1..])),
        None => (body, None),
    };
    let (int, frac) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    let digits = |p: &str| p.bytes().all(|b| b.is_ascii_digit());
    let mantissa_ok = digits(int) && digits(frac) && !(int.is_empty() && frac.is_empty());
    let exponent_ok = exponent.is_none_or(|e| {
        let e = e.strip_prefix(['+', '-']).unwrap_or(e);
        !e.is_empty() && digits(e)
    });
    if !mantissa_ok || !exponent_ok {
        return None;
    }
    let text = &t[..t.len() - (unsigned.len() - body.len())];
    text.parse().ok()
}
