use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
#[error("{0}")]
pub struct RsaError(pub String);

type Limbs = Vec<u32>;

fn from_be(bytes: &[u8]) -> Limbs {
    let mut out: Limbs = bytes
        .rchunks(4)
        .map(|c| c.iter().fold(0u32, |acc, &b| (acc << 8) | u32::from(b)))
        .collect();
    trim(&mut out);
    out
}

fn to_be(limbs: &[u32], len: usize) -> Vec<u8> {
    let mut out = vec![0u8; len];
    for (i, limb) in limbs.iter().enumerate() {
        for (j, byte) in limb.to_le_bytes().into_iter().enumerate() {
            let k = i * 4 + j;
            if k < len {
                out[len - 1 - k] = byte;
            }
        }
    }
    out
}

fn trim(x: &mut Limbs) {
    while x.last() == Some(&0) {
        x.pop();
    }
}

fn bits(x: &[u32]) -> usize {
    x.last().map_or(0, |top| {
        (x.len() - 1) * 32 + (32 - top.leading_zeros() as usize)
    })
}

fn bit(x: &[u32], i: usize) -> bool {
    x.get(i / 32).is_some_and(|l| (l >> (i % 32)) & 1 == 1)
}

fn ge(a: &[u32], b: &[u32]) -> bool {
    if a.len() != b.len() {
        return a.len() > b.len();
    }
    for (x, y) in a.iter().rev().zip(b.iter().rev()) {
        if x != y {
            return x > y;
        }
    }
    true
}

fn sub_assign(a: &mut Limbs, b: &[u32]) {
    let mut borrow = 0i64;
    for (i, limb) in a.iter_mut().enumerate() {
        let d = i64::from(*limb) - i64::from(b.get(i).copied().unwrap_or(0)) - borrow;
        borrow = i64::from(d < 0);
        *limb = d.rem_euclid(1 << 32) as u32;
    }
    trim(a);
}

fn shl1_or(a: &mut Limbs, low: bool) {
    let mut carry = u32::from(low);
    for limb in a.iter_mut() {
        let next = *limb >> 31;
        *limb = (*limb << 1) | carry;
        carry = next;
    }
    if carry != 0 {
        a.push(carry);
    }
}

fn mul(a: &[u32], b: &[u32]) -> Limbs {
    let mut out = vec![0u32; a.len() + b.len()];
    for (i, &x) in a.iter().enumerate() {
        let mut carry = 0u64;
        for (j, &y) in b.iter().enumerate() {
            let t = u64::from(x) * u64::from(y) + u64::from(out[i + j]) + carry;
            out[i + j] = t as u32;
            carry = t >> 32;
        }
        out[i + b.len()] = carry as u32;
    }
    trim(&mut out);
    out
}

fn rem(x: &[u32], n: &[u32]) -> Limbs {
    let mut r = Limbs::new();
    for i in (0..bits(x)).rev() {
        shl1_or(&mut r, bit(x, i));
        trim(&mut r);
        if ge(&r, n) {
            sub_assign(&mut r, n);
        }
    }
    r
}

pub fn modpow(base: &[u8], exponent: &[u8], modulus: &[u8]) -> Vec<u8> {
    let n = from_be(modulus);
    let e = from_be(exponent);
    let b = rem(&from_be(base), &n);
    let mut acc: Limbs = vec![1];
    for i in (0..bits(&e)).rev() {
        acc = rem(&mul(&acc, &acc), &n);
        if bit(&e, i) {
            acc = rem(&mul(&acc, &b), &n);
        }
    }
    to_be(&acc, modulus.len())
}

pub fn encrypt_pkcs1(
    modulus: &[u8],
    exponent: &[u8],
    message: &[u8],
    mut random: impl FnMut(&mut [u8]),
) -> Result<Vec<u8>, RsaError> {
    let modulus = &modulus[modulus.iter().take_while(|&&b| b == 0).count()..];
    let k = modulus.len();
    if k < 64 || modulus.last().is_some_and(|b| b % 2 == 0) {
        return Err(RsaError("RSA modulus is not a usable public key".into()));
    }
    if message.len() + 11 > k {
        return Err(RsaError("message too long for the RSA key".into()));
    }
    let mut padding = vec![0u8; k - message.len() - 3];
    for byte in padding.iter_mut() {
        while *byte == 0 {
            random(std::slice::from_mut(byte));
        }
    }
    let block = [&[0, 2][..], &padding, &[0], message].concat();
    Ok(modpow(&block, exponent, modulus))
}
