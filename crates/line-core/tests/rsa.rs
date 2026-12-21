use line_core::rsa::{encrypt_pkcs1, modpow};

const N: &str = "00aa352bc64ad2171e5897733a723e8cb28c31b878dd91fda9365bcc510ddc3b13d8fa92af992d232110520194bcabe240769c9b60359f81615649251c2671b211f0d91b63f69b2aedf9d631b06d80ae72a4905a3d5ae3b8d22633e7e9b477ac5a4a9116346559e89d0e1345c8065501ab137418f379f7500d5c93ae98d308ff3f";
const D: &str = "00a69902aec53f5bf78cf93885059ba9b57db990f964ce67bd7f825cbb1d58e9ce647be6a5cfc539743c783829f07e41279db16df7bea4d04b88dc71615b53bfd96b9dad0e423aebcd634554ca4d9d22eeb6d6b4fdc2cd594fd3863d6d474d674ddb26f4840bfcf657ef328f8f5ce6c08cf061c15826c1ae7732eed9dac7a4e8b9";
const OPENSSL_CIPHERTEXT: &str = "19ee600c3d786698e0b97b2ecd0e677c16a096d8ca0d9b78b079e91b14fa91849b8a3c65131da669323af3aa8224f01a77ceba93f43c6a6c7aceab769ac448a4f58cd3962fc3eb3c728c91e99aa3b73b07671fe8352b28abfd505cf9578dbbb8a40f7f559013f2edaa203d809b87603efcfc87f0bdb5006cd142139e595d3767";

fn unpad(block: &[u8]) -> &[u8] {
    assert_eq!(&block[..2], [0, 2]);
    let end = block[2..].iter().position(|&b| b == 0).unwrap() + 2;
    assert!(end >= 10);
    &block[end + 1..]
}

#[test]
fn decrypts_openssl_pkcs1() {
    let n = hex::decode(N).unwrap();
    let block = modpow(
        &hex::decode(OPENSSL_CIPHERTEXT).unwrap(),
        &hex::decode(D).unwrap(),
        &n[1..],
    );
    assert_eq!(unpad(&block), b"line login");
}

#[test]
fn encrypts_pkcs1_v15() {
    let n = hex::decode(N).unwrap();
    let mut counter = 0u8;
    let ct = encrypt_pkcs1(&n, &[1, 0, 1], b"secret message", |buf| {
        for b in buf {
            *b = counter;
            counter = counter.wrapping_add(1);
        }
    })
    .unwrap();
    assert_eq!(ct.len(), 128);
    let block = modpow(&ct, &hex::decode(D).unwrap(), &n[1..]);
    assert_eq!(unpad(&block), b"secret message");
    assert!(block[2..block.len() - 15].iter().all(|&b| b != 0));
}

#[test]
fn rejects_bad_keys_and_long_messages() {
    let n = hex::decode(N).unwrap();
    assert!(encrypt_pkcs1(&n, &[3], &[7; 118], |b| b.fill(1)).is_err());
    assert!(encrypt_pkcs1(&[0xff; 16], &[3], b"x", |b| b.fill(1)).is_err());
    assert_eq!(modpow(&[4], &[3], &[0x0b]), [9]);
}
