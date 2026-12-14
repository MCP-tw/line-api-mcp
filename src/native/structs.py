"""
Thrift struct field maps for the native client (field id → name, nested types).

Source of each map:
  [app]   read from the LINE for Mac 26.5.0 binary (the struct's Thrift write(): names, types, ids)
  [apk]   CHRLINE / LINE IDL ids, confirmed against LINE for Android 26.19.0 (jm8.* / k75.* struct
          classes, scratchpad/android/AUDIT.md); not checked in the Mac binary
  [chr]   CHRLINE / long-known LINE IDL ids for structs the app only reads (no names in the binary).
          NOT verified by the binary / APK audits (AUDIT_MAC, AUDIT_E2EE_MEDIA, android/AUDIT):
          an earlier note said they were checked against the Mac read() functions, but that check is
          not documented. These maps only affect how responses are parsed, never what is sent;
          fix here if a live response differs.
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
    # [app] ProfileService.getProfile response (AUDIT_ALL B: {1: Profile}, same Profile ids)
    "GetProfileResponse": {1: ("profile", "Profile")},
    # [app] ids / types from the Mac read() functions (names: CHRLINE): Chat 0x102887a30 (1 i32,
    # 2 string, 3 i64, 4 bool, 5 i64, 6 string, 7 string, 8 struct), ChatExtra 0x1028876a0 (1, 2
    # struct), GroupExtra 0x102886778 (1 string, 2 bool, 3 string, 4 map, 5 map, …)
    "ChatExtra": {1: ("groupExtra", "GroupExtra"), 2: ("peerToPeerExtra", "raw")},
    "GroupExtra": {1: ("creator", "s"), 2: ("preventedJoinByTicket", "?"), 3: ("invitationTicket", "s"),
                   4: ("memberMids", "m:i"), 5: ("inviteeMids", "m:i")},
    # [app] Mac read(): GetChatsResponse 0x10288ae5c {1 list}, GetAllChatMidsResponse 0x10288a958
    # {1 set, 2 set} (also [apk] jm8.ma / jm8.ha)
    "GetChatsResponse": {1: ("chats", "l:Chat")},
    "GetAllChatMidsResponse": {1: ("memberChatMids", "l:s"), 2: ("invitedChatMids", "l:s")},
    # [app] Mac full sync (src/native/fullsync.py), read() + struct→DataSet key functions:
    # RelationService get{User,Bot}{Friend,Block}Ids / getUserRecommendIds responses: 1 set<string>
    # (app keys userFriendMids / botFriendMids / userMids / botMids), 2 string next page token
    # (nextUserPageToken / nextBotPageToken); read() 0x1027ec418, 0x1027ec848, 0x1027ed0a8,
    # 0x1027ed4d8, 0x1027ecc78 (keys 0x102a5e6b0, 0x102a5eaac, 0x102a5f2a4, 0x102a5f6a0, 0x102a5eea8)
    "RelationIdsResponse": {1: ("mids", "l:s"), 2: ("nextPageToken", "s")},
    # GetContactsV3Response read() 0x1027e5cbc {1 list<ContactEntryV3> responses} (key 0x102a59d88);
    # entries kept as field ids, converted by fullsync.contact_from_v3
    "GetContactsV3Response": {1: ("responses", "l:raw")},
    # ProfileService GetProfilesResponse read() 0x1027db7e0 {1 list<Profile> profiles} (key
    # 0x102a4d698). Profile ids: the map above (getProfile, tested live); not re-read for this list.
    "GetProfilesResponse": {1: ("profiles", "l:Profile")},
    # TalkService Configurations read() 0x10287eff0 {1 i64 revision, 2 map configMap}
    "Configurations": {1: ("revision", "i"), 2: ("configMap", "m:s")},
    # SettingsService GetResponse read() 0x1027f25a0 {1 value} (key 0x102a2045c; value: 1 value,
    # 2 updateTimeMillis, 3 scope, 4 scopeKey — kept as field ids)
    "SettingsGetResponse": {1: ("value", "raw")},
    # [chr] (unverified)
    "Contact": {1: ("mid", "s"), 2: ("createdTime", "i"), 10: ("type", "i"), 11: ("status", "i"),
                21: ("relation", "i"), 22: ("displayName", "s"), 23: ("phoneticName", "s"),
                24: ("pictureStatus", "s"), 25: ("thumbnailUrl", "s"), 26: ("statusMessage", "s"),
                27: ("displayNameOverridden", "s"), 37: ("picturePath", "s")},
    "ContactEntry": {1: ("userStatus", "i"), 2: ("snapshotTimeMillis", "i"), 3: ("contact", "Contact")},
    "GetContactsV2Response": {1: ("contacts", "m:ContactEntry")},
    # [app] Mac read(): MessageBox 0x10287cd30 (1 string, 2 i32, 4 struct, 5 i64, 6 i64, 7 list,
    # 8 i64, 9 i64, 10 i64), MessageBoxList 0x10287d870 (1 list, 2 bool); names: CHRLINE
    "MessageBox": {1: ("id", "s"), 2: ("midType", "i"), 4: ("lastDeliveredMessageId", "MessageBoxV2MessageId"),
                   5: ("lastSeenMessageId", "i"), 6: ("unreadCount", "i"), 7: ("lastMessages", "l:Message"),
                   8: ("lastRemovedMessageId", "i"), 9: ("lastRemovedTime", "i"), 10: ("hiddenAtMessageId", "i")},
    "MessageBoxList": {1: ("messageBoxes", "l:MessageBox"), 2: ("hasNext", "?")},
    # [apk] TMessageReadRange jm8.sh, Entry jm8.th (android/AUDIT §4.5)
    "TMessageReadRangeEntry": {1: ("startMessageId", "i"), 2: ("endMessageId", "i"), 3: ("startTime", "i"),
                               4: ("endTime", "i")},
    "TMessageReadRange": {1: ("chatId", "s"), 2: ("ranges", "m:l:TMessageReadRangeEntry")},
    # [apk] jm8.g9 (android/AUDIT §5.1)
    "E2EENegotiationResult": {1: ("allowedTypes", "l:i"), 2: ("publicKey", "E2EEPublicKey"), 3: ("specVersion", "i")},
    # [chr] (unverified)
    "E2EEGroupSharedKey": {1: ("keyVersion", "i"), 2: ("groupKeyId", "i"), 3: ("creator", "s"),
                           4: ("creatorKeyId", "i"), 5: ("receiver", "s"), 6: ("receiverKeyId", "i"),
                           7: ("encryptedSharedKey", "b"), 8: ("allowedTypes", "l:i"), 9: ("specVersion", "i")},
    "Operation": {1: ("revision", "i"), 2: ("createdTime", "i"), 3: ("type", "i"), 4: ("reqSeq", "i"),
                  5: ("checksum", "s"), 7: ("status", "i"), 10: ("param1", "s"), 11: ("param2", "s"),
                  12: ("param3", "s"), 20: ("message", "Message")},
    "OperationResponse": {1: ("operations", "l:Operation"), 2: ("hasMoreOps", "?"),
                          3: ("globalEvents", "TGlobalEvents"), 4: ("individualEvents", "TIndividualEvents")},
    # [app] OperationResponse read() 0x102879688: 3 struct → 0x102878d3c (member +0x28, converter
    # key "globalEvents" 0x102a87bd8), 4 struct → 0x10287920c (+0x58, "individualEvents").
    # TGlobalEvents read 0x102878d3c: 1 map<i32, GlobalEvent> events, 2 i64 lastRevision;
    # TIndividualEvents read 0x10287920c: 1 set<i32> events, 2 i64 lastRevision;
    # GlobalEvent read 0x102878960 + converter 0x102a871e4–0x102a8744c: 1 i32 type,
    # 2 i32 minDelayInMinutes, 3 i32 maxDelayInMinutes, 4 i64 createTimeMillis, 5 bool maxDelayHardLimit
    "TGlobalEvents": {1: ("events", "m:GlobalEvent"), 2: ("lastRevision", "i")},
    "TIndividualEvents": {1: ("events", "l:i"), 2: ("lastRevision", "i")},
    "GlobalEvent": {1: ("type", "i"), 2: ("minDelayInMinutes", "i"), 3: ("maxDelayInMinutes", "i"),
                    4: ("createTimeMillis", "i"), 5: ("maxDelayHardLimit", "?")},
    "FullSyncResponse": {1: ("reasons", "l:i"), 2: ("nextRevision", "i")},
    "SyncResponse": {1: ("operationResponse", "OperationResponse"), 2: ("fullSyncResponse", "FullSyncResponse"),
                     3: ("partialFullSyncResponse", "raw")},
    # [apk] k75.i (android/AUDIT §3.1)
    "RefreshAccessTokenResponse": {1: ("accessToken", "s"), 2: ("durationUntilRefreshInSec", "i"),
                                   3: ("retryPolicy", "raw"), 4: ("tokenIssueTimeEpochSec", "i"),
                                   5: ("refreshToken", "s")},
    # [apk] jm8.k8 (android/AUDIT §6.5)
    "DetermineMediaMessageFlowResponse": {1: ("flowMap", "m:i"), 2: ("cacheTtlMillis", "i")},
}

# Fields of `Message` we write when sending (same ids as above, [app]), in field-id order (the
# order the apps' Message write() uses). Which ones are set is decided per platform in client.py.
MESSAGE_WRITE = {"from": (11, 1), "to": (11, 2), "toType": (8, 3), "id": (11, 4), "createdTime": (10, 5),
                 "deliveredTime": (10, 6), "text": (11, 10), "hasContent": (2, 14), "contentType": (8, 15),
                 "contentMetadata": (13, 18), "sessionId": (3, 19), "chunks": (15, 20),
                 "relatedMessageId": (11, 21), "messageRelationType": (8, 22),
                 "relatedMessageServiceCode": (8, 24), "reactions": (15, 27)}
# element type of the list fields above (reactions: list<Reaction struct>, written empty by Android)
MESSAGE_LIST_ELEM = {"chunks": 11, "reactions": 12}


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
