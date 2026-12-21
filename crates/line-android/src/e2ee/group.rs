use super::crypto::{generate_key, shared_secret, unwrap_group_key, wrap_group_key};
use super::keys::{ChatState, GroupSharedKey, KeyServer};
use super::state::E2ee;
use super::{
    talk_code, E2eeError, Result, CREATOR_KEY_UNAVAILABLE, KEY_VERSION, MY_KEY_MISSING, NOT_FOUND,
    RETRY_PLAIN_CODES, SHARED_KEY_UNDECRYPTABLE, UNRESOLVABLE_KEY_CODES,
};

impl E2ee {
    fn store_group_key(
        &mut self,
        chat_mid: &str,
        group_key_id: i32,
        private: [u8; 32],
    ) -> Result<[u8; 32]> {
        self.group_keys
            .entry(chat_mid.to_string())
            .or_default()
            .insert(group_key_id, private);
        self.save_group_keys(chat_mid)?;
        Ok(private)
    }

    fn unwrap_for(
        &mut self,
        rpc: &impl KeyServer,
        chat_mid: &str,
        sk: &GroupSharedKey,
    ) -> Result<()> {
        let my_key_id = sk.receiver_key_id;
        if !self.my_keys.contains_key(&my_key_id) {
            return Err(E2eeError::OwnKeyMissing(format!(
                "{chat_mid}: group key {} is wrapped for key {my_key_id}, which this device does not have",
                sk.group_key_id
            )));
        }
        let creator = self.public_key(rpc, &sk.creator, sk.creator_key_id)?;
        let private = unwrap_group_key(
            &shared_secret(self.my_private(my_key_id)?, &creator)?,
            &sk.encrypted_shared_key,
        )?;
        self.store_group_key(chat_mid, sk.group_key_id, private)?;
        Ok(())
    }

    pub fn fetch_group_key(
        &mut self,
        rpc: &impl KeyServer,
        chat_mid: &str,
        group_key_id: i32,
    ) -> Result<[u8; 32]> {
        if let Some(k) = self
            .group_keys
            .get(chat_mid)
            .and_then(|g| g.get(&group_key_id))
        {
            return Ok(*k);
        }
        let slot = (chat_mid.to_string(), group_key_id);
        if let Some(bad) = self.bad_group.get(&slot) {
            return Err(E2eeError::Unresolvable(format!(
                "Group E2EE key is known to be unresolvable ({bad}). groupKeyId={group_key_id}"
            )));
        }
        let sk = rpc.get_e2ee_group_shared_key(KEY_VERSION, chat_mid, group_key_id)?;
        let my_key_id = sk.receiver_key_id;
        if !self.my_keys.contains_key(&my_key_id) {
            self.bad_group.insert(slot, MY_KEY_MISSING);
            return Err(E2eeError::Failed(format!(
                "{chat_mid}: group key {group_key_id} is not wrapped for a key of this device"
            )));
        }
        let creator = match self.fetch_public_key(rpc, &sk.creator, sk.creator_key_id) {
            Ok(k) => k,
            Err(e) => {
                if matches!(e, E2eeError::Unresolvable(_)) || e.has_code(&UNRESOLVABLE_KEY_CODES) {
                    self.bad_group.insert(slot, CREATOR_KEY_UNAVAILABLE);
                }
                return Err(e);
            }
        };
        let private = self
            .my_private(my_key_id)
            .and_then(|mine| shared_secret(mine, &creator))
            .and_then(|shared| unwrap_group_key(&shared, &sk.encrypted_shared_key))
            .inspect_err(|_| {
                self.bad_group.insert(slot, SHARED_KEY_UNDECRYPTABLE);
            })?;
        self.store_group_key(chat_mid, sk.group_key_id, private)
    }

    pub fn register_group_key(
        &mut self,
        rpc: &impl KeyServer,
        chat_mid: &str,
    ) -> Result<Option<GroupSharedKey>> {
        let mine_id = self.latest_my_key_id();
        let mine = *self.my_private(mine_id)?;
        let members = rpc.get_last_e2ee_public_keys(chat_mid)?;
        if members.is_empty() {
            return Ok(None);
        }
        let (group_private, _) = generate_key();
        let (mut mids, mut key_ids, mut wrapped, mut own_wrapped) =
            (Vec::new(), Vec::new(), Vec::new(), None);
        for (mid, pk) in &members {
            let w = wrap_group_key(&shared_secret(&mine, &pk.key_data)?, &group_private);
            if *mid == self.mid {
                if pk.key_id != mine_id {
                    return Err(E2eeError::OwnKeyMissing(format!(
                        "{chat_mid}: the server lists our key {}, this device uses {mine_id}",
                        pk.key_id
                    )));
                }
                own_wrapped = Some(w.clone());
            }
            mids.push(mid.clone());
            key_ids.push(pk.key_id);
            wrapped.push(w);
        }
        for (mid, pk) in members {
            if mid == self.mid {
                continue;
            }
            let key_id = pk.key_id;
            self.add_public_key(&mid, pk, None, None)?;
            if let Some(Some(info)) = self.negotiation.get(&mid) {
                if info.key_id != key_id {
                    let info = ChatState {
                        key_id,
                        ..info.clone()
                    };
                    self.set_state(&mid, Some(info))?;
                }
            }
        }
        let sk = match rpc.register_e2ee_group_key(KEY_VERSION, chat_mid, &mids, &key_ids, &wrapped)
        {
            Ok(sk) => sk,
            Err(e) => {
                let e = E2eeError::from(e);
                if e.has_code(&RETRY_PLAIN_CODES) {
                    self.mark_plain(chat_mid)?;
                    return Ok(None);
                }
                return Err(e);
            }
        };
        if own_wrapped.is_some_and(|w| w == sk.encrypted_shared_key) {
            self.store_group_key(chat_mid, sk.group_key_id, group_private)?;
        } else {
            self.unwrap_for(rpc, chat_mid, &sk)?;
        }
        self.set_state(chat_mid, Some(ChatState::of_group(&sk)))?;
        Ok(Some(sk))
    }

    pub(super) fn negotiate_group(
        &mut self,
        rpc: &impl KeyServer,
        chat_mid: &str,
    ) -> Result<Option<ChatState>> {
        let sk = match rpc.get_last_e2ee_group_shared_key(KEY_VERSION, chat_mid) {
            Ok(sk) => sk,
            Err(e) if talk_code(&e) == Some(NOT_FOUND) => self.register_group_key(rpc, chat_mid)?,
            Err(e) => return Err(e.into()),
        };
        let Some(sk) = sk else {
            self.mark_plain(chat_mid)?;
            return Ok(None);
        };
        if !self.my_keys.contains_key(&sk.receiver_key_id) {
            self.set_state(chat_mid, Some(ChatState::of_group(&sk)))?;
            return match self.register_group_key(rpc, chat_mid)? {
                Some(new) => Ok(Some(ChatState::of_group(&new))),
                None => {
                    self.mark_plain(chat_mid)?;
                    Ok(None)
                }
            };
        }
        let info = ChatState::of_group(&sk);
        self.set_state(chat_mid, Some(info.clone()))?;
        if !self
            .group_keys
            .get(chat_mid)
            .is_some_and(|g| g.contains_key(&sk.group_key_id))
        {
            self.unwrap_for(rpc, chat_mid, &sk)?;
        }
        Ok(Some(info))
    }
}
