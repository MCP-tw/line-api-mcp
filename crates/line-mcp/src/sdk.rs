use std::any::Any;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use line_android::login::{LoginEvents, LoginResult};
use line_store::{Package, Store};
use serde_json::{Map, Value};

use crate::backend::{self, Account, Backend, Call, Reply};

fn error(e: line_sdk::Error) -> backend::Error {
    let e = e.translate();
    backend::Error {
        need_login: e.need_login(),
        message: e.to_string(),
    }
}

fn blob(b: line_sdk::Blob) -> Reply {
    Reply {
        value: Value::Object(b.info),
        data: Some(b.data),
    }
}

pub struct Sdk {
    store: Store,
}

impl Sdk {
    pub fn new(store: Store) -> Self {
        Self { store }
    }
}

struct Forward<'a>(&'a mut dyn LoginEvents);

impl LoginEvents for Forward<'_> {
    fn status(&mut self, message: &str) {
        self.0.status(message);
    }

    fn qr(&mut self, url: &str) {
        self.0.qr(url);
    }

    fn pin(&mut self, pin: &str) {
        self.0.pin(pin);
    }
}

impl Backend for Sdk {
    fn open(&self) -> backend::Result<Arc<dyn Account>> {
        Ok(Arc::new(
            line_sdk::Account::open_in(self.store.clone()).map_err(error)?,
        ))
    }

    fn has_saved_login(&self) -> bool {
        line_sdk::login::has_saved_login(&self.store).unwrap_or(false)
    }

    fn login(&self, events: &mut dyn LoginEvents) -> backend::Result<Option<LoginResult>> {
        line_sdk::login::login(&self.store, &mut Forward(events))
            .map(Some)
            .map_err(error)
    }

    fn login_email(
        &self,
        email: &str,
        password: &str,
        events: &mut dyn LoginEvents,
    ) -> backend::Result<Option<LoginResult>> {
        line_sdk::login::login_email(&self.store, email, password, &mut Forward(events))
            .map(Some)
            .map_err(error)
    }

    fn logout(&self, account: Option<Arc<dyn Account>>, forget_certificate: bool) -> Value {
        let account = account
            .as_deref()
            .and_then(|a| a.as_any().downcast_ref::<line_sdk::Account>());
        match line_sdk::login::logout(&self.store, account, forget_certificate) {
            Ok(result) => serde_json::to_value(result).unwrap_or(Value::Null),
            Err(e) => {
                let mut out = Map::new();
                out.insert("error".into(), error(e).message.into());
                Value::Object(out)
            }
        }
    }

    fn store(&self) -> Store {
        self.store.clone()
    }
}

impl Account for line_sdk::Account {
    fn as_any(&self) -> &dyn Any {
        self
    }

    fn mid(&self) -> String {
        line_sdk::Account::mid(self).to_string()
    }

    fn store(&self) -> Store {
        line_sdk::Account::store(self).clone()
    }

    fn call(&self, call: &Call) -> backend::Result<Reply> {
        let value = match call {
            Call::Whoami {} => Ok(self.whoami()),
            Call::SearchContacts {
                query,
                limit,
                refresh,
            } => self.search_contacts(query, *limit, *refresh),
            Call::SearchGroups {
                query,
                limit,
                include_invited,
                refresh,
            } => self.search_groups(query, *limit, *include_invited, *refresh),
            Call::ListRecentChats {
                limit,
                refresh,
                exclude_official,
            } => self.list_recent_chats(*limit, *refresh, *exclude_official),
            Call::GetMessages {
                chat_id,
                count,
                before_message_id,
                mark_as_read,
                refresh,
            } => self.get_messages(
                chat_id,
                *count,
                before_message_id.as_deref(),
                *mark_as_read,
                *refresh,
            ),
            Call::SendMessage {
                chat_id,
                text,
                reply_to_message_id,
            } => self.send_message(chat_id, text, reply_to_message_id.as_deref()),
            Call::UnsendMessage {
                chat_id,
                message_id,
            } => self.unsend_message(chat_id, message_id),
            Call::ListUnread {
                limit,
                messages_per_chat,
                exclude_official,
                refresh,
            } => self.list_unread(*limit, *messages_per_chat, *exclude_official, *refresh),
            Call::GetGroupMembers {
                chat_id,
                include_invitees,
            } => self.get_group_members(chat_id, *include_invitees),
            Call::SearchMessages {
                chat_id,
                query,
                max_pages,
                limit,
            } => self.search_messages(chat_id, query, *max_pages, *limit),
            Call::GetReadStatus {
                chat_id,
                message_ids,
                count,
                mine_only,
                refresh,
            } => self.get_read_status(
                chat_id,
                message_ids.as_deref().unwrap_or_default(),
                *count,
                *mine_only,
                *refresh,
            ),
            Call::SendMedia {
                chat_id,
                file_path,
                quality,
                as_file,
            } => self.send_media(chat_id, file_path, quality, *as_file),
            Call::SendImages {
                chat_id,
                file_paths,
                quality,
            } => self.send_images(chat_id, file_paths, quality),
            Call::GetMedia {
                chat_id,
                message_id,
                original,
                save,
            } => {
                return self
                    .get_media(chat_id, message_id, *original, *save)
                    .map(blob)
                    .map_err(error);
            }
            Call::GetStickerImage {
                chat_id,
                message_id,
                package_id,
                sticker_id,
            } => {
                return self
                    .get_sticker_image(
                        chat_id.as_deref(),
                        message_id.as_deref(),
                        package_id.as_deref(),
                        sticker_id.as_deref(),
                    )
                    .map(blob)
                    .map_err(error);
            }
            Call::ListFrequentStickers { limit, days } => {
                self.list_frequent_stickers(*limit, *days)
            }
            Call::ListOwnedStickers { refresh } => self.list_owned_stickers(*refresh),
            Call::ListPackageStickers { package_id } => self.list_package_stickers(package_id),
            Call::SendSticker {
                chat_id,
                package_id,
                sticker_id,
                reply_to_message_id,
            } => self.send_sticker(
                chat_id,
                package_id,
                sticker_id,
                reply_to_message_id.as_deref(),
            ),
            Call::React {
                chat_id,
                message_id,
                reaction,
            } => self.react(chat_id, message_id, Some(reaction.as_str())),
            Call::ForwardMessage {
                from_chat_id,
                message_id,
                to_chat_id,
            } => self.forward_message(from_chat_id, message_id, to_chat_id),
            Call::GetAnnouncements { chat_id } => self.get_announcements(chat_id),
            Call::GetNotes { chat_id, limit } => self.get_notes(chat_id, *limit),
            Call::GetNoteComments {
                chat_id,
                post_id,
                limit,
            } => self.get_note_comments(chat_id, post_id, *limit),
            Call::CommentNote {
                chat_id,
                post_id,
                text,
            } => self.comment_note(chat_id, post_id, text),
            Call::CallStart {
                chat_id,
                audio_file,
                record_to,
                max_seconds,
            } => self.call_start(
                chat_id,
                audio_file.as_deref(),
                record_to.as_deref(),
                max_seconds.map(|m| m.max(0) as u64),
            ),
            Call::CallAnswer {
                call_id,
                audio_file,
                record_to,
                max_seconds,
            } => self.call_answer(
                call_id,
                audio_file.as_deref(),
                record_to.as_deref(),
                max_seconds.map(|m| m.max(0) as u64),
            ),
            Call::CallDecline { call_id } => self.call_decline(call_id),
            Call::CallHangup => self.call_hangup(),
            Call::CallStatus => self.call_status(),
            Call::CreatePost { chat_id, text } => self.create_post(chat_id, text),
            Call::UpdatePost {
                chat_id,
                post_id,
                text,
            } => self.update_post(chat_id.as_deref(), post_id, text),
            Call::DeletePost { chat_id, post_id } => self.delete_post(chat_id.as_deref(), post_id),
            Call::LikePost {
                chat_id,
                post_id,
                like,
            } => self.like_post(chat_id.as_deref(), post_id, like),
            Call::SharePost {
                chat_id,
                post_id,
                to_chat_id,
            } => self.share_post(chat_id.as_deref(), post_id, to_chat_id),
            Call::SendLocation {
                chat_id,
                latitude,
                longitude,
                title,
                address,
            } => self.send_location(
                chat_id,
                *latitude,
                *longitude,
                title.as_deref(),
                address.as_deref(),
            ),
            Call::ListAlbums { chat_id, cursor } => {
                self.list_albums(chat_id.as_deref(), cursor.as_deref())
            }
            Call::GetAlbumPhotos {
                chat_id,
                album_id,
                cursor,
            } => self.get_album_photos(chat_id, album_id, cursor.as_deref()),
            Call::GetAlbumPhoto {
                chat_id,
                album_id,
                oid,
                save,
            } => {
                return self
                    .get_album_photo(chat_id, album_id, oid, *save)
                    .map(blob)
                    .map_err(error);
            }
            Call::CreateAlbum { chat_id, title } => self.create_album(chat_id, title),
            Call::RenameAlbum {
                chat_id,
                album_id,
                title,
            } => self.rename_album(chat_id, album_id, title),
            Call::DeleteAlbum { chat_id, album_id } => self.delete_album(chat_id, album_id),
            Call::AddAlbumPhotos {
                chat_id,
                album_id,
                file_paths,
            } => self.add_album_photos(chat_id, album_id, file_paths),
        };
        value.map(Reply::from).map_err(error)
    }

    fn names(&self, ids: &[String]) -> backend::Result<HashMap<String, String>> {
        line_sdk::Account::names(self, ids).map_err(error)
    }

    fn official_chats(&self, ids: &[String]) -> backend::Result<HashSet<String>> {
        self.official_set(ids).map_err(error)
    }

    fn format_message(&self, message: &Value, names: &HashMap<String, String>) -> Value {
        self.format(message, names)
    }

    fn owned_package(&self, package_id: &str) -> backend::Result<Package> {
        line_sdk::Account::owned_package(self, package_id).map_err(error)
    }

    fn session_replaced(&self) -> bool {
        line_sdk::Account::session_replaced(self)
    }

    fn ensure_events(&self) -> backend::Result<()> {
        line_sdk::Account::ensure_events(self).map_err(error)
    }

    fn stop_events(&self) {
        line_sdk::Account::stop_events(self);
    }

    fn events_status(&self) -> Option<Value> {
        line_sdk::Account::events_status(self).ok().flatten()
    }

    fn check_ready(&self) -> backend::Result<()> {
        line_sdk::Account::check_ready(self).map_err(error)
    }

    fn before_action(&self) {
        self.pacer().before_action();
    }
}
