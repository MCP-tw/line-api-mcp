"""
Thrift struct field maps for the native client (field id → name, nested types).

Source of each map:
  [app]   read from the LINE for Mac 26.5.0 binary (the struct's Thrift write(): names, types, ids)
  [chr]   CHRLINE / long-known LINE IDL ids for structs the app only reads (no names in the binary);
          to be confirmed on the first logged-in run — fix here if a field comes back elsewhere.
"""

from __future__ import annotations

# value spec: "s" str, "b" bytes, "i" int, "?" bool, "m:<spec>" map str→spec, "l:<spec>" list,
#             or a struct name

STRUCTS: dict[str, dict[int, tuple[str, str]]] = {
    # [app]
    "Message": {1: ("from", "s"), 2: ("to", "s"), 3: ("toType", "i"), 4: ("id", "s"), 5: ("createdTime", "i"),
                6: ("deliveredTime", "i"), 10: ("text", "s"), 11: ("location", "Location"), 14: ("hasContent", "?"),
                15: ("contentType", "i"), 17: ("contentPreview", "b"), 18: ("contentMetadata", "m:s"),
                19: ("sessionId", "i"), 20: ("chunks", "l:b"), 21: ("relatedMessageId", "s"),
                22: ("messageRelationType", "i"), 23: ("readCount", "i"), 24: ("relatedMessageServiceCode", "i"),
                25: ("appExtensionType", "i"), 27: ("reactions", "l:raw")},
    "Location": {1: ("title", "s"), 2: ("address", "s"), 3: ("latitude", "f"), 4: ("longitude", "f"),
                 5: ("phone", "s"), 6: ("categoryId", "s"), 7: ("provider", "i")},
    "Profile": {1: ("mid", "s"), 3: ("userid", "s"), 10: ("phone", "s"), 11: ("email", "s"), 12: ("regionCode", "s"),
                20: ("displayName", "s"), 21: ("phoneticName", "s"), 22: ("pictureStatus", "s"),
                23: ("thumbnailUrl", "s"), 24: ("statusMessage", "s"), 33: ("picturePath", "s")},
    "Chat": {1: ("type", "i"), 2: ("chatMid", "s"), 3: ("createdTime", "i"), 4: ("notificationDisabled", "?"),
             5: ("favoriteTimestamp", "i"), 6: ("chatName", "s"), 7: ("picturePath", "s"), 8: ("extra", "ChatExtra")},
    "E2EEPublicKey": {1: ("version", "i"), 2: ("keyId", "i"), 4: ("keyData", "b"), 5: ("createdTime", "i")},
    "MessageBoxV2MessageId": {1: ("deliveredTime", "i"), 2: ("messageId", "i")},
    # [chr]
    "ChatExtra": {1: ("groupExtra", "GroupExtra"), 2: ("peerToPeerExtra", "raw")},
    "GroupExtra": {1: ("creator", "s"), 2: ("preventedJoinByTicket", "?"), 3: ("invitationTicket", "s"),
                   4: ("memberMids", "m:i"), 5: ("inviteeMids", "m:i")},
    "GetChatsResponse": {1: ("chats", "l:Chat")},
    "GetAllChatMidsResponse": {1: ("memberChatMids", "l:s"), 2: ("invitedChatMids", "l:s")},
    "Contact": {1: ("mid", "s"), 2: ("createdTime", "i"), 10: ("type", "i"), 11: ("status", "i"),
                21: ("relation", "i"), 22: ("displayName", "s"), 23: ("phoneticName", "s"),
                24: ("pictureStatus", "s"), 25: ("thumbnailUrl", "s"), 26: ("statusMessage", "s"),
                27: ("displayNameOverridden", "s"), 37: ("picturePath", "s")},
    "ContactEntry": {1: ("userStatus", "i"), 2: ("snapshotTimeMillis", "i"), 3: ("contact", "Contact")},
    "GetContactsV2Response": {1: ("contacts", "m:ContactEntry")},
    "MessageBox": {1: ("id", "s"), 2: ("midType", "i"), 4: ("lastDeliveredMessageId", "MessageBoxV2MessageId"),
                   5: ("lastSeenMessageId", "i"), 6: ("unreadCount", "i"), 7: ("lastMessages", "l:Message"),
                   8: ("lastRemovedMessageId", "i"), 9: ("lastRemovedTime", "i"), 10: ("hiddenAtMessageId", "i")},
    "MessageBoxList": {1: ("messageBoxes", "l:MessageBox"), 2: ("hasNext", "?")},
    "TMessageReadRangeEntry": {1: ("startMessageId", "i"), 2: ("endMessageId", "i"), 3: ("startTime", "i"),
                               4: ("endTime", "i")},
    "TMessageReadRange": {1: ("chatId", "s"), 2: ("ranges", "m:l:TMessageReadRangeEntry")},
    "E2EENegotiationResult": {1: ("allowedTypes", "l:i"), 2: ("publicKey", "E2EEPublicKey"), 3: ("specVersion", "i")},
    "E2EEGroupSharedKey": {1: ("keyVersion", "i"), 2: ("groupKeyId", "i"), 3: ("creator", "s"),
                           4: ("creatorKeyId", "i"), 5: ("receiver", "s"), 6: ("receiverKeyId", "i"),
                           7: ("encryptedSharedKey", "b"), 8: ("allowedTypes", "l:i"), 9: ("specVersion", "i")},
    "Operation": {1: ("revision", "i"), 2: ("createdTime", "i"), 3: ("type", "i"), 4: ("reqSeq", "i"),
                  5: ("checksum", "s"), 7: ("status", "i"), 10: ("param1", "s"), 11: ("param2", "s"),
                  12: ("param3", "s"), 20: ("message", "Message")},
    "OperationResponse": {1: ("operations", "l:Operation"), 2: ("hasMoreOps", "?"),
                          3: ("globalEvents", "raw"), 4: ("individualEvents", "raw")},
    "FullSyncResponse": {1: ("reasons", "l:i"), 2: ("nextRevision", "i")},
    "SyncResponse": {1: ("operationResponse", "OperationResponse"), 2: ("fullSyncResponse", "FullSyncResponse"),
                     3: ("partialFullSyncResponse", "raw")},
    "RefreshAccessTokenResponse": {1: ("accessToken", "s"), 2: ("durationUntilRefreshInSec", "i"),
                                   3: ("retryPolicy", "raw"), 4: ("tokenIssueTimeEpochSec", "i"),
                                   5: ("refreshToken", "s")},
    "DetermineMediaMessageFlowResponse": {1: ("flowMap", "m:i"), 2: ("cacheTtlMillis", "i")},
}

# Fields of `Message` we write when sending (same ids as above, [app]).
MESSAGE_WRITE = {"from": (11, 1), "to": (11, 2), "toType": (8, 3), "id": (11, 4), "createdTime": (10, 5),
                 "text": (11, 10), "hasContent": (2, 14), "contentType": (8, 15),
                 "contentMetadata": (13, 18), "sessionId": (3, 19), "chunks": (15, 20),
                 "relatedMessageId": (11, 21), "messageRelationType": (8, 22),
                 "relatedMessageServiceCode": (8, 24)}


def _s(v):
    return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else v


def convert(value, spec: str):
    """Thrift-decoded value (ids, bytes) → named / decoded Python value per `spec`."""
    if value is None:
        return None
    if spec == "s":
        return _s(value)
    if spec in ("b", "raw", "i", "?", "f"):
        return value
    if spec.startswith("l:"):
        return [convert(v, spec[2:]) for v in (value or [])]
    if spec.startswith("m:"):
        return {_s(k): convert(v, spec[2:]) for k, v in (value or {}).items()}
    return struct(value, spec)


def struct(value: dict | None, name: str) -> dict | None:
    if not isinstance(value, dict):
        return value
    fields = STRUCTS[name]
    out = {}
    for fid, v in value.items():
        if fid in fields:
            key, spec = fields[fid]
            out[key] = convert(v, spec)
        else:
            out[f"_{fid}"] = v                      # unknown field: kept for inspection
    return out
