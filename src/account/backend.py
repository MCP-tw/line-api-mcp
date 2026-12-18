"""
What a platform has to provide for `Account`: low-level calls in one normalised shape, plus
the platform's own login / logout. Each platform (src/chrome, src/native, ...) implements it;
`Account` (account.py) holds every rule that is the same on all platforms.

Normalised shapes (plain dicts, field names as in LINE's Thrift IDL):
  message   {"id", "from", "to", "contentType", "text", "contentMetadata", "createdTime",
             "deliveredTime", "relatedMessageId", "location", "_e2eeError"?}  (decrypted)
  box       {"id", "unreadCount", "lastSeenMessageId", "lastMessages": [message]}
  contact   {"mid", "displayName", "displayNameOverridden", "statusMessage", "type", "capableBuddy"}
  group     {"chatMid", "chatName", "extra": {"groupExtra": {"memberMids": {}, "inviteeMids": {}}}}
  ranges    {member mid: [{"startMessageId", "endMessageId"}]}
"""

from __future__ import annotations

from typing import Any, Callable


class LineError(Exception):
    """An error from LINE or from the client. `need_login` is true when the session is gone
    (token invalid and not refreshable, device logged out) and a new login is required."""

    def __init__(self, message: str, code: Any = None, need_login: bool = False):
        super().__init__(message)
        self.code = code
        self.need_login = need_login


class NotLoggedIn(LineError):
    def __init__(self, message: str = "Not logged in"):
        super().__init__(message, need_login=True)


class Backend:
    """Low-level calls of one logged-in platform session. Subclasses override everything that
    raises NotImplementedError; the rest has a sensible default."""

    platform = "?"

    # identity
    mid: str
    profile: dict

    @property
    def e2ee_enabled(self) -> bool:
        return False

    # Whether message_boxes() carries unreadCount / lastMessages. LINE for Android asks for neither
    # (withUnreadCount false, lastMessagesPerMessageBoxCount 0), so its boxes have none.
    box_unread_counts = True
    box_last_messages = True
    # Why list_unread is off when box_unread_counts is False (None: the generic message).
    unread_unsupported_reason: str | None = None

    # Whether message_boxes() (the chat list) is available. LINE for Android only calls
    # getMessageBoxes during a FULL_SYNC, so its backend has none; without a box's
    # lastSeenMessageId no read receipt is sent either.
    chat_list_supported = True

    # Whether a chat's messages can be read from the server (recent_messages / previous_messages).
    # LINE for Android never asks for them in normal use (only its full sync / repair does), so
    # its backend has no history: only messages sent in this process are known.
    history_supported = True
    history_unsupported_reason: str | None = None

    # Whether read_ranges() is fetched once per chat and kept (LINE for Android, ij8.e.a()):
    # Account then ignores refresh for it.
    read_ranges_once = False

    # Whether send_media() works. The native clients (Mac / Android) have it disabled: their upload
    # formats are not verified against the apps (see src/native/media.py).
    media_send_supported = True

    # Whether {@<squareMemberMid>} mentions work in Square (m…) chats (LINE for Mac only).
    square_mentions_supported = False

    # ── lists ──

    def all_contact_ids(self) -> list[str]:
        raise NotImplementedError

    def contacts(self, mids: list[str], force: bool = False) -> dict[str, dict]:
        """mid -> contact ({} when unknown). Platforms cache these themselves."""
        raise NotImplementedError

    def group_member_contacts(self, mids: list[str]) -> dict[str, dict]:
        """Contacts for a group's member list (Android asks with another syncReason)."""
        return self.contacts(mids)

    def all_chat_mids(self, include_invited: bool = False) -> list[str]:
        raise NotImplementedError

    def groups(self, chat_mids: list[str], force: bool = False) -> dict[str, dict]:
        """chat mid -> group (missing when unknown)."""
        raise NotImplementedError

    def message_boxes(self) -> list[dict]:
        """One page of the chat list, with up to 5 last messages per chat."""
        raise NotImplementedError

    def message_box(self, chat_id: str) -> dict | None:
        """A single chat's box when it is not in the list page (None if not supported)."""
        return None

    # ── messages ──

    def recent_messages(self, chat_id: str) -> list[dict]:
        """Latest page (up to 50) of a chat, decrypted, any order."""
        raise NotImplementedError

    def previous_messages(self, chat_id: str, anchor: dict, count: int = 50) -> list[dict]:
        """Messages older than `anchor` (a message from this chat), decrypted."""
        raise NotImplementedError

    def read_ranges(self, chat_id: str) -> dict:
        raise NotImplementedError

    def send_chat_checked(self, chat_id: str, message_id: str) -> None:
        raise NotImplementedError

    def compose_mentions(self, parts: list) -> tuple[str, dict]:
        raise NotImplementedError

    def send_text(self, chat_id: str, text: str, metadata: dict | None, reply_to: str | None) -> dict:
        """sendMessage; returns the server's message (at least "id", "createdTime")."""
        raise NotImplementedError

    def is_e2ee_chat(self, chat_id: str) -> bool:
        return False

    def unsend(self, message_id: str) -> None:
        raise NotImplementedError

    def unsend_time_limit_ms(self) -> int:
        return 24 * 60 * 60 * 1000

    def react(self, chat_id: str, message_id: str, reaction: str | None) -> None:
        raise NotImplementedError("message reactions are only supported on LINE for Android")

    def forward_message(self, from_chat_id: str, message: dict, to_chat_id: str) -> dict:
        raise NotImplementedError("forwarding messages is only supported on LINE for Android")

    def get_announcements(self, chat_id: str) -> list[dict]:
        raise NotImplementedError("reading group announcements is only supported on LINE for Android")

    def get_notes(self, chat_id: str, limit: int = 10) -> dict:
        raise NotImplementedError("reading group notes is only supported on LINE for Android")

    def get_note_comments(self, chat_id: str, post_id: str, limit: int = 20) -> dict:
        raise NotImplementedError("reading group note comments is only supported on LINE for Android")

    def comment_note(self, chat_id: str, post_id: str, text: str,
                     recall_infos: list[dict] | None = None) -> dict:
        raise NotImplementedError("commenting on group notes is only supported on LINE for Android")

    # ── media ──

    def send_media(self, chat_id: str, data: bytes, name: str, quality: str, as_file: bool) -> dict:
        """Returns the sent message plus {"flow": 1|2, "content_type", "name", "notes"} and,
        when available, "local_message" (the decrypted message as sent)."""
        raise NotImplementedError

    def send_image_group(self, chat_id: str, items: list[bytes], quality: str) -> list[dict]:
        """Several images sent as one group; one result per image (as send_media)."""
        raise NotImplementedError("sending image groups is not available on this platform")

    def media_object_info(self, message: dict) -> dict:
        """object_info.obs before saving a file ({} when the platform does not check)."""
        return {}

    def download_media(self, message: dict, preview: bool) -> dict:
        """{"data": bytes, "mime": str | None}"""
        raise NotImplementedError

    # ── errors ──

    def translate(self, e: Exception) -> Exception:
        """Map a platform exception to LineError (or return it unchanged)."""
        return e


class Platform:
    """A way of talking to LINE (Chrome extension, LINE for Mac, ...): opening the saved
    session, logging in and out. Implementations live next to their backend."""

    name = "?"            # "chrome", "mac", ...
    label = "?"           # human-readable, e.g. "LINE Chrome extension 3.7.2"

    def check(self) -> None:
        """Raises when this platform can no longer be used at all."""

    def notice(self) -> str | None:
        """Something the user should know at login (e.g. an announced end of service)."""
        return None

    def has_saved_login(self) -> bool:
        raise NotImplementedError

    def open(self) -> Backend:
        """Backend for the saved session; raises NotLoggedIn."""
        raise NotImplementedError

    def login_flow(self) -> Callable:
        """flow(on_qr, on_pin, on_status) -> result (.mid, .e2ee_key_ids) | None; for LoginSession."""
        raise NotImplementedError

    def logout(self, backend: Backend | None, forget_certificate: bool = False) -> dict:
        """Server logout (errors ignored) and local cleanup of tokens / keys / certificate."""
        raise NotImplementedError

    def translate(self, e: Exception) -> Exception:
        """Map a platform exception to LineError, also when no account is open yet."""
        return e
