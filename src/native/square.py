"""
LINE for Mac 26.5.0 (build 3975) SquareService (OpenChat) calls, as the app sends them.

Every request is `method(1: <XxxRequest> request)` in TCompact on /SQ1 (the built-in legy
protocol is "http2" → session protocol mode 5 → "/SQ1", 0x10146b214 / 0x101533828), with the
same headers as TalkService commands. The request structs are filled from a DataSet whose keys
the app sets; the DataSet → struct converters set a field when its key exists (count(key),
e.g. 0x102a2efe8), so an empty string the app puts in is still written. Field ids are those of
the struct writers (addresses below). Evidence: line-api-research/scratchpad/re/AUDIT_MAC_SQUARE.md.

Mid types (first letter, 0x101cd5d00): s Square 3, m Square chat 4, p Square member 5, t thread 7.
"""

from __future__ import annotations

import time
import uuid

from . import structs as ST

SQ_PATH = "/SQ1"

# getJoinedSquareChats page size (requestJoinedSquareChats 0x10240b0e4: `mov w1, #0x32`)
JOINED_CHATS_LIMIT = 50
# FetchSquareChatEventTask::fetchEvent 0x1014955e0: limit 200 (0x1014957f8)
CHAT_EVENTS_LIMIT = 200
# SquareMemberListController 0x100dea16c: getSquareChatMembers limit 200 (0x100dea29c)
CHAT_MEMBERS_LIMIT = 200
# SquareService::sendMessage 0x102419574: SquareMessage.fromType 4 (0x1024196e8)
FROM_TYPE_USER = 4
TO_TYPE_SQUARE_CHAT = 4
# A reply's Message fields (0x101d2a84c): relatedMessageServiceCode = 2 when the chat id starts
# with "m" (QString::startsWith('m', Qt::CaseSensitive) 0x1005f0804 → cinc, e.g. 0x1009c9c2c and
# 0x100a16de4), else 1; messageRelationType REPLY 3 (0x101d2a8a8).
REPLY_SERVICE_CODE_SQUARE = 2
MESSAGE_RELATION_REPLY = 3


class SquareUnsupported(NotImplementedError):
    """What the app does here could not be settled from the binary; nothing is sent."""


def is_square_chat(mid: str | None) -> bool:
    return bool(mid) and mid[:1] in "mM"


def is_square_thread(mid: str | None) -> bool:
    return bool(mid) and mid[:1] in "tT"


def _s(v):
    return ST._s(v)


def _message(sq_msg: dict | None) -> dict | None:
    """SquareMessage {1 message, 3 fromType, 4 squareMessageRevision, 5 state, 6 threadInfo}
    (read 0x102839694); the Message inside has the Talk Message field ids (read 0x10284b4c8)."""
    if not isinstance(sq_msg, dict) or not isinstance(sq_msg.get(1), dict):
        return None
    m = ST.struct(sq_msg[1], "Message") or {}
    if sq_msg.get(3) is not None:
        m["fromType"] = sq_msg[3]
    if sq_msg.get(4) is not None:
        m["squareMessageRevision"] = sq_msg[4]
    if sq_msg.get(5) is not None:
        m["state"] = sq_msg[5]
    return m


def _chat(c: dict) -> dict:
    """SquareChat (read 0x102827418): 1 squareChatMid, 2 squareMid, 3 type, 4 name,
    5 chatImageObsHash, 6 squareChatRevision, 7 maxMemberCount, 8 state, 9 invitationUrl,
    10 messageVisibility, 11 ableToSearchMessage."""
    return {"squareChatMid": _s(c.get(1)), "squareMid": _s(c.get(2)), "type": c.get(3),
            "name": _s(c.get(4)), "chatImageObsHash": _s(c.get(5)), "squareChatRevision": c.get(6),
            "maxMemberCount": c.get(7), "state": c.get(8)}


def _chat_member(m: dict | None) -> dict:
    """SquareChatMember: 1 squareMemberMid, 2 squareChatMid, 3 revision, 4 membershipState,
    5 notificationForMessage, 6 notificationForNewMember."""
    m = m if isinstance(m, dict) else {}
    return {"squareMemberMid": _s(m.get(1)), "squareChatMid": _s(m.get(2)), "revision": m.get(3),
            "membershipState": m.get(4)}


def _chat_status(st: dict | None) -> dict:
    """SquareChatStatus: 3 lastMessage (SquareMessage), 4 senderDisplayName, 5 otherStatus
    {1 memberCount, 2 unreadMessageCount, 3 markedAsReadMessageId, 4 mentionedMessageId,
    5 notifiedMessageType, 6 badges}."""
    st = st if isinstance(st, dict) else {}
    other = st.get(5) if isinstance(st.get(5), dict) else {}
    return {"lastMessage": _message(st.get(3)), "senderDisplayName": _s(st.get(4)),
            "memberCount": other.get(1), "unreadMessageCount": other.get(2),
            "markedAsReadMessageId": _s(other.get(3)), "mentionedMessageId": _s(other.get(4))}


def _member(m: dict) -> dict:
    """SquareMember: 1 squareMemberMid, 2 squareMid, 3 displayName, 4 profileImageObsHash,
    5 ableToReceiveMessage, 7 membershipState, 8 role, 9 revision, 12 createdAt."""
    return {"squareMemberMid": _s(m.get(1)), "squareMid": _s(m.get(2)), "displayName": _s(m.get(3)),
            "profileImageObsHash": _s(m.get(4)), "membershipState": m.get(7), "role": m.get(8),
            "revision": m.get(9), "createdAt": m.get(12)}


class SquareService:
    """SquareService calls of one NativeClient (LINE for Mac)."""

    def __init__(self, client):
        self.c = client
        self.chats: dict[str, dict] = {}            # squareChatMid → {"chat", "myMember", "status"}
        self.member_names: dict[str, str] = {}      # squareMemberMid → display name (seen in answers)
        self.message_chat: dict[str, str] = {}      # message id → squareChatMid (for unsend)
        self.sync_tokens: dict[str, str] = {}       # message id → its event's syncToken (paging)
        self.opened: set[str] = set()               # chats whose events were fetched (flow A)
        # squareChatMid → {sMemberMid: latest read message id}, from notifiedMarkAsRead events
        # (the app's ChatReadCounter history for Square chats, AUDIT_MAC_SQUARE §12)
        self.read_marks: dict[str, dict[str, int]] = {}

    def _call(self, method: str, request: list):
        return self.c.call(method, [[12, 1, request]], path=SQ_PATH)

    # ── chat list ──

    def get_joined_square_chats(self) -> list[dict]:
        """requestJoinedSquareChats (SquareService vtable 0x105e43278 +0x248 → 0x10240aff4 →
        0x10240b0e4): GetJoinedSquareChatsRequest {2 continuationToken (only when not empty,
        0x102e2bd38), 3 limit 50}; the answer handler 0x1025fad50 stores each chat with
        chat["myMember"] = chatMembers[squareChatMid] and asks again with the answer's
        continuationToken until it is empty (0x1025fb300–0x1025fb354).
        Response (read 0x10283e298): 1 chats, 2 chatMembers map, 3 statuses map, 4 continuationToken."""
        token, out = "", []
        while True:
            req = ([[11, 2, token]] if token else []) + [[8, 3, JOINED_CHATS_LIMIT]]
            res = self._call("getJoinedSquareChats", req) or {}
            members = res.get(2) if isinstance(res.get(2), dict) else {}
            statuses = res.get(3) if isinstance(res.get(3), dict) else {}
            for raw in res.get(1) or []:
                if not isinstance(raw, dict):
                    continue
                chat = _chat(raw)
                key = raw.get(1)
                item = {"chat": chat, "myMember": _chat_member(members.get(key)),
                        "status": _chat_status(statuses.get(key))}
                self.chats[chat["squareChatMid"]] = item
                me = item["myMember"]["squareMemberMid"]
                last = item["status"]["lastMessage"]
                if last and last.get("from") and item["status"]["senderDisplayName"]:
                    self.member_names.setdefault(last["from"], item["status"]["senderDisplayName"])
                out.append(item)
                if me:
                    self.member_names.setdefault(me, "")
            token = _s(res.get(4)) or ""
            if not token:
                return out

    def my_member_mid(self, chat_mid: str) -> str | None:
        """getMyMemberIdWithChatId (SquareService +0x38 → 0x1023ff83c): squareMid of the chat
        (0x1023ff9a0) → the own squareMemberMid of that Square (+0x30 → 0x1023ff72c), both kept
        by pushSquareChat 0x10241d054 from chat["myMember"].squareMemberMid."""
        item = self.chats.get(chat_mid)
        if item is None:
            self.get_joined_square_chats()
            item = self.chats.get(chat_mid)
        return ((item or {}).get("myMember") or {}).get("squareMemberMid") or None

    # ── messages ──

    def _events(self, chat_mid: str, res: dict) -> list[dict]:
        """FetchSquareChatEventsResponse (read 0x102835c38): 1 subscription, 2 events, 3 syncToken,
        4 continuationToken. SquareEvent (0x1028352e4): 1 createdTime, 2 type, 3 payload,
        4 syncToken, 5 eventStatus; payload (union, 0x102859ff0) field 1 receiveMessage and
        2 sendMessage carry {1 squareChatMid, 2 squareMessage, ...} with senderDisplayName at 3
        (receiveMessage) / 4 (sendMessage)."""
        msgs = []
        for ev in (res or {}).get(2) or []:
            if not isinstance(ev, dict) or not isinstance(ev.get(3), dict):
                continue
            payload = ev[3]
            if isinstance(payload.get(7), dict):
                self._mark_read_event(chat_mid, payload[7])
            for fid, name_fid in ((1, 3), (2, 4)):
                body = payload.get(fid)
                if not isinstance(body, dict):
                    continue
                m = _message(body.get(2))
                if not m or not m.get("id"):
                    continue
                m["_syncToken"] = _s(ev.get(4))
                if m["_syncToken"]:
                    self.sync_tokens[m["id"]] = m["_syncToken"]
                m["_eventCreatedTime"] = ev.get(1)
                name = _s(body.get(name_fid))
                if name and m.get("from"):
                    self.member_names[m["from"]] = name
                self.message_chat[m["id"]] = chat_mid
                msgs.append(m)
        return msgs

    def _mark_read_event(self, chat_mid: str, body: dict) -> None:
        """payload 7 notifiedMarkAsRead (union case 0x10285a438 → read 0x102851308):
        {1 squareChatMid, 2 sMemberMid, 4 messageId}. SquareMergeTask turns it into a Talk
        operation 55 {param1 squareChatMid, param2 sMemberMid, param3 messageId} (0x1025a7b88–
        0x1025a7c20) for ChatServiceImpl's ChatMergeTask, whose op-55 path ends in
        ChatReadCounter::updateHistoryByRead 0x101d4305c: the member's read position only moves
        forward (new id > last, else "update history by read failed")."""
        chat = _s(body.get(1)) or chat_mid
        member, mid = _s(body.get(2)), _s(body.get(4))
        try:
            n = int(mid or "")
        except ValueError:
            return
        if not member or n <= 0:
            return
        marks = self.read_marks.setdefault(chat, {})
        if n > marks.get(member, 0):
            marks[member] = n

    def fetch_chat_events(self, chat_mid: str, sync_token: str = "", continuation_token: str = "",
                          subscription_id: int = 0) -> tuple[list[dict], dict]:
        """FetchSquareChatEventTask::fetchEvent 0x1014955e0 (opening a chat): keys limit 200,
        subscriptionId, syncToken, squareChatMid, inclusive 1, continuationToken, all always put
        in → FetchSquareChatEventsRequest (write 0x10283581c) {1 subscriptionId, 2 squareChatMid,
        3 syncToken, 4 limit, 6 inclusive, 7 continuationToken}. A fresh client has no stored
        syncToken / continuationToken / subscription: "", "", 0."""
        if is_square_thread(chat_mid):
            raise SquareUnsupported("Square threads (t…) are not supported: the thread's own "
                                    "squareChatMid (task+0x40) is not known here")
        req = [[10, 1, subscription_id], [11, 2, chat_mid], [11, 3, sync_token],
               [8, 4, CHAT_EVENTS_LIMIT], [8, 6, 1], [11, 7, continuation_token]]
        res = self._call("fetchSquareChatEvents", req) or {}
        self.opened.add(chat_mid)
        return self._events(chat_mid, res), {"syncToken": _s(res.get(3)) or "",
                                             "continuationToken": _s(res.get(4)) or ""}

    def fetch_previous(self, chat_mid: str, sync_token: str, limit: int) -> list[dict]:
        """Scrolling back (ChatMessageList::fetchPrevMessages 0x101d313a4 → SquareService +0x1a0 →
        requestGetPreviousMessages 0x10241e520): keys limit, syncToken (of the oldest shown
        message), direction 2, squareChatMid → {2 squareChatMid, 3 syncToken, 4 limit,
        5 direction}. The app refuses when the oldest message has no syncToken (0x101d317d8)."""
        if not sync_token:
            raise SquareUnsupported("the oldest message has no syncToken; LINE for Mac does not "
                                    "fetch earlier messages then (0x101d317d8)")
        req = [[11, 2, chat_mid], [11, 3, sync_token], [8, 4, int(limit)], [8, 5, 2]]
        res = self._call("fetchSquareChatEvents", req) or {}
        return self._events(chat_mid, res)

    # ── send / unsend / read ──

    def send_message(self, chat_mid: str, text: str, metadata: dict | None = None,
                     reply_to: str | None = None) -> dict:
        """SquareService::sendMessage 0x102419574 with the message the composer builds
        (0x101d2bc20, same as a Talk message): from = getMyMemberIdWithChatId when the message has
        none (0x1024195e4–0x102419694; aborts when that is empty), SquareMessage {1 message
        (0x102e33df0), 3 fromType 4 (0x102e33e98)}, SendMessageRequest {1 reqSeq = the message's
        reqSeqV2 (0x101cf3204, the shared "_lrsv2" counter), 2 squareChatMid = message.to,
        3 squareMessage}. Response {1 createdSquareMessage} (read 0x102839e9c). A reply carries
        relatedMessageId / messageRelationType 3 / relatedMessageServiceCode 2 (0x101d2a84c)."""
        if is_square_thread(chat_mid):
            raise SquareUnsupported("sending to Square threads (t…) is not supported")
        me = self.my_member_mid(chat_mid)
        if not me:
            raise LookupError("not a member of this Square chat (no squareMemberMid from "
                              "getJoinedSquareChats); LINE for Mac does not send then")
        msg = {"from": me, "to": chat_mid, "toType": TO_TYPE_SQUARE_CHAT,
               "id": "l" + str(uuid.uuid4()).upper(), "createdTime": int(time.time() * 1000),
               "text": text, "contentType": 0, "contentMetadata": dict(metadata or {})}
        if reply_to:
            # 0x101d2a84c sets relatedMessageId (0x102e4001c), relatedMessageServiceCode (0x102e40150,
            # key "relatedMessageServiceCode") = 2 for an m… chat, messageRelationType 3 (0x102e40080);
            # no contentMetadata is added for a reply.
            msg.update({"relatedMessageId": str(reply_to), "messageRelationType": MESSAGE_RELATION_REPLY,
                        "relatedMessageServiceCode": REPLY_SERVICE_CODE_SQUARE})
        seq = self.c._send_message_seq()
        sq_msg = [[12, 1, self.c._message_fields(msg)], [8, 3, FROM_TYPE_USER]]
        res = self._call("sendMessage", [[8, 1, seq], [11, 2, chat_mid], [12, 3, sq_msg]]) or {}
        sent = _message(res.get(1)) or {}
        out = {**msg, **{k: v for k, v in sent.items() if k in ("id", "createdTime")}}
        self.message_chat[out["id"]] = chat_mid
        return out

    def unsend_message(self, chat_mid: str, message_id: str) -> dict:
        """requestUnsendMessage (SquareService vtable slot at 0x105e43450 → 0x10242066c): keys
        squareChatMid (0x102e2ac2c), messageId (0x102e2ac60), threadMid only for a thread
        (0x101ceea80 → 0x102e2ac94) → UnsendMessageRequest {2 squareChatMid, 3 messageId}.
        Response {1 unsentMessage} (read 0x10283b038)."""
        res = self._call("unsendMessage", [[11, 2, chat_mid], [11, 3, message_id]]) or {}
        return _message(res.get(1)) or {}

    def mark_as_read(self, chat_mid: str, message_id: str) -> None:
        """requestMarkAsRead (vtable slot at 0x105e433f0 → 0x10241a0f0): keys messageId
        (0x102e2a88c), squareChatMid (0x102e2a858), threadMid only for a thread → MarkAsReadRequest
        {2 squareChatMid, 4 messageId} (write 0x10283a6d4)."""
        self._call("markAsRead", [[11, 2, chat_mid], [11, 4, message_id]])

    # ── members ──

    def get_chat_members(self, chat_mid: str) -> list[dict]:
        """SquareMemberListController 0x100dea16c → SquareService +0x1f8 (0x10241922c): keys
        squareChatMid, limit 200, continuationToken (the controller's, "" at first) →
        GetSquareChatMembersRequest {1 squareChatMid, 2 continuationToken, 3 limit}. Response
        (read 0x102838cdc) {1 squareChatMembers, 2 continuationToken}; the list asks for the next
        page with that token (scrolling to the end), here until it is empty."""
        token, out = "", []
        while True:
            res = self._call("getSquareChatMembers",
                             [[11, 1, chat_mid], [11, 2, token], [8, 3, CHAT_MEMBERS_LIMIT]]) or {}
            for raw in res.get(1) or []:
                if isinstance(raw, dict):
                    m = _member(raw)
                    if m["squareMemberMid"] and m["displayName"]:
                        self.member_names[m["squareMemberMid"]] = m["displayName"]
                    out.append(m)
            nxt = _s(res.get(2)) or ""
            if not nxt or nxt == token:
                return out
            token = nxt
