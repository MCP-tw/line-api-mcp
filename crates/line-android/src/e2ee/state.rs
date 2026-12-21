use std::collections::{BTreeMap, HashMap, HashSet};

use base64::{engine::general_purpose::STANDARD, Engine};
use line_store::Store;
use serde_json::{Map, Value};

use super::crypto::{public_of, shared_secret};
use super::keys::{spec_or_default, ChatState, KeyServer, PublicKey};
use super::{is_user, E2eeError, Result, KEY_VERSION, UNRESOLVABLE_KEY_CODES};

const NEGOTIATION: &str = "e2eeNegotiation";
const PUBLIC_KEYS: &str = "e2eePublicKeys";
const GROUP_KEYS: &str = "e2eeGroupKeys";

pub struct E2ee {
    pub(super) store: Store,
    pub(super) mid: String,
    pub(super) my_keys: BTreeMap<i32, [u8; 32]>,
    pub(super) public_keys: HashMap<String, BTreeMap<i32, PublicKey>>,
    pub(super) group_keys: HashMap<String, BTreeMap<i32, [u8; 32]>>,
    pub(super) negotiation: HashMap<String, Option<ChatState>>,
    pub(super) bad_public: HashSet<(String, i32)>,
    pub(super) bad_group: HashMap<(String, i32), &'static str>,
    own_key_dropped: bool,
}

impl E2ee {
    pub fn load(store: Store, mid: &str) -> Result<Self> {
        let my_keys: BTreeMap<i32, [u8; 32]> = store
            .e2ee_keys(mid)
            .all()?
            .into_iter()
            .filter_map(|k| {
                Some((
                    i32::try_from(k.key_id).ok()?,
                    k.private_key.try_into().ok()?,
                ))
            })
            .collect();
        if my_keys.is_empty() {
            return Err(E2eeError::Failed(
                "No E2EE keys stored for this account; run the native QR login again".into(),
            ));
        }
        let local = store.local(mid);
        let negotiation = local
            .section(NEGOTIATION)?
            .into_iter()
            .map(|(chat, v)| (chat, serde_json::from_value(v).ok()))
            .collect();
        let public_keys = local
            .section(PUBLIC_KEYS)?
            .into_iter()
            .filter_map(|(mid, v)| Some((mid, serde_json::from_value(v).ok()?)))
            .collect();
        let group_keys = local
            .section(GROUP_KEYS)?
            .into_iter()
            .map(|(chat, v)| (chat, decode_group_keys(&v)))
            .collect();
        Ok(Self {
            mid: mid.to_string(),
            store,
            my_keys,
            public_keys,
            group_keys,
            negotiation,
            bad_public: HashSet::new(),
            bad_group: HashMap::new(),
            own_key_dropped: false,
        })
    }

    pub fn mid(&self) -> &str {
        &self.mid
    }

    pub fn latest_my_key_id(&self) -> i32 {
        *self
            .my_keys
            .keys()
            .next_back()
            .expect("at least one key is loaded")
    }

    pub fn my_key_ids(&self) -> impl Iterator<Item = i32> + '_ {
        self.my_keys.keys().copied()
    }

    pub(super) fn my_private(&self, key_id: i32) -> Result<&[u8; 32]> {
        self.my_keys.get(&key_id).ok_or_else(|| {
            E2eeError::Failed(format!(
                "E2EE private key {key_id} not available; run the native QR login again"
            ))
        })
    }

    pub fn own_key_dropped(&self) -> bool {
        self.own_key_dropped
    }

    pub fn drop_own_key(&mut self) {
        self.own_key_dropped = true;
        self.bad_public.clear();
        self.bad_group.clear();
    }

    pub fn chat_state(&self, chat_mid: &str) -> Option<Option<&ChatState>> {
        self.negotiation.get(chat_mid).map(Option::as_ref)
    }

    pub(super) fn set_state(&mut self, chat_mid: &str, info: Option<ChatState>) -> Result<()> {
        let value = serde_json::to_value(&info).expect("chat state serializes");
        self.negotiation.insert(chat_mid.to_string(), info);
        Ok(self
            .store
            .local(&self.mid)
            .put(NEGOTIATION, chat_mid, Some(&value))?)
    }

    pub fn mark_plain(&mut self, chat_mid: &str) -> Result<()> {
        self.set_state(chat_mid, None)
    }

    pub(super) fn save_group_keys(&self, chat_mid: &str) -> Result<()> {
        let keys: Map<String, Value> = self
            .group_keys
            .get(chat_mid)
            .into_iter()
            .flatten()
            .map(|(id, k)| (id.to_string(), Value::String(STANDARD.encode(k))))
            .collect();
        Ok(self
            .store
            .local(&self.mid)
            .put(GROUP_KEYS, chat_mid, Some(&Value::Object(keys)))?)
    }

    pub(super) fn add_public_key(
        &mut self,
        mid: &str,
        pk: PublicKey,
        allowed: Option<Vec<i32>>,
        spec: Option<i32>,
    ) -> Result<Vec<u8>> {
        let slot = self.public_keys.entry(mid.to_string()).or_default();
        let prev = slot.get(&pk.key_id);
        let entry = PublicKey {
            allowed_types: allowed.or_else(|| prev.and_then(|p| p.allowed_types.clone())),
            spec_version: spec.or_else(|| prev.and_then(|p| p.spec_version)),
            ..pk
        };
        let data = entry.key_data.clone();
        slot.insert(entry.key_id, entry);
        let value = serde_json::to_value(&*slot).expect("public keys serialize");
        self.store
            .local(&self.mid)
            .put(PUBLIC_KEYS, mid, Some(&value))?;
        Ok(data)
    }

    fn known_public_key(&self, mid: &str, key_id: i32) -> Option<Vec<u8>> {
        if mid == self.mid {
            if let Some(private) = self.my_keys.get(&key_id) {
                return public_of(private).ok().map(Vec::from);
            }
        }
        self.public_keys
            .get(mid)?
            .get(&key_id)
            .map(|pk| pk.key_data.clone())
    }

    pub(super) fn public_key(
        &mut self,
        rpc: &impl KeyServer,
        mid: &str,
        key_id: i32,
    ) -> Result<Vec<u8>> {
        if let Some(data) = self.known_public_key(mid, key_id) {
            return Ok(data);
        }
        let pk = rpc.get_e2ee_public_key(mid, KEY_VERSION, key_id)?;
        self.add_public_key(mid, pk, None, None)
    }

    pub fn fetch_public_key(
        &mut self,
        rpc: &impl KeyServer,
        mid: &str,
        key_id: i32,
    ) -> Result<Vec<u8>> {
        if let Some(data) = self.known_public_key(mid, key_id) {
            return Ok(data);
        }
        if self.bad_public.contains(&(mid.to_string(), key_id)) {
            return Err(E2eeError::Unresolvable(format!(
                "User E2EE public key is known to be unresolvable. keyId={key_id} ({mid})"
            )));
        }
        self.public_key(rpc, mid, key_id).inspect_err(|e| {
            if e.has_code(&UNRESOLVABLE_KEY_CODES) {
                self.bad_public.insert((mid.to_string(), key_id));
            }
        })
    }

    pub fn negotiate(
        &mut self,
        rpc: &impl KeyServer,
        chat_mid: &str,
        force: bool,
    ) -> Result<Option<ChatState>> {
        if !force {
            if let Some(info) = self.negotiation.get(chat_mid) {
                let Some(info) = info.clone() else {
                    return Ok(None);
                };
                let key_id = info.key_id;
                if is_user(chat_mid) {
                    if key_id != 0
                        && !self
                            .public_keys
                            .get(chat_mid)
                            .is_some_and(|k| k.contains_key(&key_id))
                    {
                        let pk = rpc.get_e2ee_public_key(chat_mid, KEY_VERSION, key_id)?;
                        self.add_public_key(
                            chat_mid,
                            pk,
                            Some(info.allowed_types.clone()),
                            Some(info.spec_version),
                        )?;
                    }
                } else if key_id != 0
                    && !self
                        .group_keys
                        .get(chat_mid)
                        .is_some_and(|g| g.contains_key(&key_id))
                {
                    self.mark_plain(chat_mid)?;
                    return Ok(None);
                }
                return Ok(Some(info));
            }
        }
        if is_user(chat_mid) {
            self.negotiate_user(rpc, chat_mid)
        } else {
            self.negotiate_group(rpc, chat_mid)
        }
    }

    fn negotiate_user(&mut self, rpc: &impl KeyServer, mid: &str) -> Result<Option<ChatState>> {
        let res = rpc.negotiate_e2ee_public_key(mid)?;
        let Some(pk) = res.public_key else {
            self.set_state(mid, None)?;
            return Ok(None);
        };
        let spec = spec_or_default(res.spec_version);
        let info = ChatState {
            spec_version: spec,
            allowed_types: res.allowed_types.clone(),
            key_id: pk.key_id,
        };
        self.add_public_key(mid, pk, Some(res.allowed_types), Some(spec))?;
        self.set_state(mid, Some(info.clone()))?;
        Ok(Some(info))
    }

    pub(super) fn channel_secret_for_send(
        &self,
        to: &str,
        my_key_id: i32,
    ) -> Result<([u8; 32], i32)> {
        let key_id = self
            .negotiation
            .get(to)
            .and_then(|i| i.as_ref())
            .map(|i| i.key_id);
        let mine = self.my_private(my_key_id)?;
        if is_user(to) {
            let keys = self.public_keys.get(to);
            if let Some(pk) = key_id.and_then(|k| keys?.get(&k)) {
                return Ok((shared_secret(mine, &pk.key_data)?, pk.key_id));
            }
            let usable = keys
                .into_iter()
                .flatten()
                .rfind(|(_, pk)| pk.allowed_types.as_ref().is_some_and(|a| !a.is_empty()));
            let (&id, pk) = usable
                .ok_or_else(|| E2eeError::Failed(format!("No usable public key for {to}")))?;
            return Ok((shared_secret(mine, &pk.key_data)?, id));
        }
        let groups = self.group_keys.get(to);
        let (&id, private) = key_id
            .and_then(|k| groups?.get_key_value(&k))
            .or_else(|| groups?.iter().next_back())
            .ok_or_else(|| E2eeError::Failed(format!("No group key for {to}")))?;
        Ok((shared_secret(private, &public_of(mine)?)?, id))
    }

    pub(super) fn next_nonce_counter(&self, to: &str) -> Result<i64> {
        Ok(self
            .store
            .counters(&self.mid)
            .next(&format!("e2eeSeq:{to}"), 1, i64::MAX, None)?)
    }
}

fn decode_group_keys(v: &Value) -> BTreeMap<i32, [u8; 32]> {
    v.as_object()
        .into_iter()
        .flatten()
        .filter_map(|(id, k)| {
            let key = STANDARD.decode(k.as_str()?).ok()?;
            Some((id.parse().ok()?, key.try_into().ok()?))
        })
        .collect()
}
