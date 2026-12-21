use line_core::error::Result;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PublicKey {
    pub key_id: i32,
    #[serde(with = "bytes")]
    pub key_data: Vec<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub allowed_types: Option<Vec<i32>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub spec_version: Option<i32>,
}

#[derive(Debug, Clone, PartialEq, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Negotiation {
    pub allowed_types: Vec<i32>,
    pub public_key: Option<PublicKey>,
    pub spec_version: Option<i32>,
}

#[derive(Debug, Clone, PartialEq, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct GroupSharedKey {
    pub key_version: i32,
    pub group_key_id: i32,
    pub creator: String,
    pub creator_key_id: i32,
    pub receiver: String,
    pub receiver_key_id: i32,
    #[serde(with = "bytes")]
    pub encrypted_shared_key: Vec<u8>,
    pub allowed_types: Vec<i32>,
    pub spec_version: Option<i32>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatState {
    pub spec_version: i32,
    pub allowed_types: Vec<i32>,
    pub key_id: i32,
}

impl ChatState {
    pub fn of_group(sk: &GroupSharedKey) -> Self {
        Self {
            spec_version: spec_or_default(sk.spec_version),
            allowed_types: sk.allowed_types.clone(),
            key_id: sk.group_key_id,
        }
    }
}

pub fn spec_or_default(spec: Option<i32>) -> i32 {
    spec.filter(|&s| s != 0)
        .unwrap_or(super::DEFAULT_SPEC_VERSION)
}

pub trait KeyServer {
    fn negotiate_e2ee_public_key(&self, mid: &str) -> Result<Negotiation>;
    fn get_e2ee_public_key(&self, mid: &str, key_version: i32, key_id: i32) -> Result<PublicKey>;
    fn get_last_e2ee_public_keys(&self, chat_mid: &str) -> Result<Vec<(String, PublicKey)>>;
    fn get_last_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
    ) -> Result<Option<GroupSharedKey>>;
    fn get_e2ee_group_shared_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        group_key_id: i32,
    ) -> Result<GroupSharedKey>;
    fn register_e2ee_group_key(
        &self,
        key_version: i32,
        chat_mid: &str,
        members: &[String],
        key_ids: &[i32],
        wrapped: &[Vec<u8>],
    ) -> Result<GroupSharedKey>;
}

pub mod bytes {
    use base64::{engine::general_purpose::STANDARD, Engine};
    use serde::de::{Error, SeqAccess, Visitor};
    use serde::{Deserializer, Serializer};

    pub fn serialize<S: Serializer>(v: &[u8], s: S) -> Result<S::Ok, S::Error> {
        s.serialize_str(&STANDARD.encode(v))
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<u8>, D::Error> {
        d.deserialize_any(BytesVisitor)
    }

    struct BytesVisitor;

    impl<'de> Visitor<'de> for BytesVisitor {
        type Value = Vec<u8>;

        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("base64 text or a byte array")
        }

        fn visit_str<E: Error>(self, v: &str) -> Result<Vec<u8>, E> {
            STANDARD.decode(v).map_err(E::custom)
        }

        fn visit_bytes<E: Error>(self, v: &[u8]) -> Result<Vec<u8>, E> {
            Ok(v.to_vec())
        }

        fn visit_unit<E: Error>(self) -> Result<Vec<u8>, E> {
            Ok(Vec::new())
        }

        fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Vec<u8>, A::Error> {
            let mut out = Vec::new();
            while let Some(b) = seq.next_element::<u8>()? {
                out.push(b);
            }
            Ok(out)
        }
    }
}
