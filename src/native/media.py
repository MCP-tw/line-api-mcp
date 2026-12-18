"""
Images / files over OBS (obs.line-apps.com) for the native clients (LINE for Mac DESKTOPMAC,
LINE for Android ANDROIDSECONDARY).

Only what the Mac binary (26.5.0, arm64 slice) or the Android APK (26.19.0) shows is done here.
Anything that came from the Chrome extension and was not found in either app is switched off
instead of guessed (the account was locked once).

SENDING
  * Mac: FILES and IMAGES, flow 1 (NativeMedia.send_mac; AUDIT_MAC_MEDIA.md §2, §4, §5, §7).
    Images (mac_image_plan, chat_image_quality default 0): MediaCheck classifies BMP / JPEG / PNG /
    GIF by magic + QImageReader; > 20 MB, >= 100 MP, or a large animation goes as a FILE; otherwise
    the bytes are sent unchanged except the JPEG EXIF date / GPS values the app overwrites
    (mac_remove_private_exif), as "<UUID>.<suffix>" with params type "image" + cat "original".
    Sequence (files; images the same with contentType 1 and the image flag):
      flow      mac_media_message_flow(chat, 14) (ChatServiceImpl::checkMediaMessageFlow): the
                configMap flag function.media.message.flow.v2.file, then the cached flowMap or one
                determineMediaMessageFlow; flow 2 → refused (not confirmed), failure → MediaFlowFailed
      reqseq    the sendMessage counter (_lrsv2): the local message takes reqSeqV2 from it
                (0x101cf0d30 → 0x101d75118) and UploadContentTask reads it (0x101cf3204)
      upload    POST https://obs.line-apps.com/r/talk/m/reqseq (0x10201273c; HttpClient request(url,
                1) = POST, 0x1020288b4 / 0x10120e0dc). Headers: X-Line-Mid "" (always added,
                addRequestHeader 0x10120fcb4 accepts an empty value), X-Line-Access (OBS token,
                0x102026e24), Connection: Keep-Alive, then the client's Content-Type
                multipart/form-data; boundary=------b122508--, User-Agent / X-Line-Application /
                x-lal, Accept-Encoding gzip, deflate (the request path has no zip / image
                extension, 0x10120ec10), Host, Content-Length. No X-Talk-Meta (only for
                multi-image groups or the FaultInjectionEnabled debug setting, 0x101fca328).
                The task's params map (reqseq, tomid, oid, X-Talk-Meta) only goes to the
                client's user data (IHttpClient vt+0x110 → HttpClient+0x370, read back by the
                callbacks), not onto the wire.
      body      mac_multipart(): params JSON {"type":"file","ver":"2.0","name","oid":"reqseq",
                "reqseq","tomid"} (0x10202970c, insertion order, string values), then the file
                with filename = basename and Content-Type by extension (0x1005bc4f8 table).
      answer    201 = success (onContentUploaded 0x101fcb594); the uploader reads x-obs-oid,
                x-obs-hash, x-line-message-gid, date, x-line-obs-talk-exception (0x102025fac);
                x-obs-oid becomes the message id (0x102e3fb88). No sendMessage: the server creates
                the message. Not retried here (the app's retry timer, 0x102026380, is not modelled).
    Flow 2 images (NativeMedia._send_mac_image_flow2, AUDIT_MAC_MEDIA §8, §9): two encrypted
    uploads (main, preview) then an E2EE sendMessage; refused for chats that would not encrypt.
    Classification (mac_classify, AUDIT_MAC_MEDIA §10): image check; else the video magic table
    (0x1005eb7a8) → AVFoundation; else the suffix set 0x105f04368 → FILE; else AVFoundation
    (0x1001f3cf0: duration, video / audio tracks; MP4 / MOV / M4A in pure Python, other containers
    through ffprobe per §15.4 — refused without it); video 1 ms..5 min, audio 1 ms..30 min and
    <= 30 MB, otherwise FILE. Video / audio flow 1: the original file, params type "video" /
    "audio" + "audlen" and "duration" (ms). Flow 2 files (_send_mac_file_flow2, §11): one
    encrypted upload to /r/talk/emf/reqid-<UUID>, E2EE sendMessage (e2eeVersion, SID emf,
    FILE_SIZE, OID). Flow 2 video (_send_mac_video_flow2, §15): ffmpeg thumbnail (kind 3), the
    original hashed (kind 1); uploads main → __ud-preview → __ud-hash on emv; E2EE sendMessage
    (e2eeVersion, SID emv, DURATION, FILE_SIZE, OID; body {"keyMaterial"}).
    Groups (send_mac_images, §12): configMap function.chatroom.multiple.image.grouping = Y →
    consecutive still images in groups of 2..10; flow 1 each upload carries X-Talk-Meta
    (Message.contentMetadata GID / GSEQ / GTOTAL), the first with GID "0", the rest with the
    x-line-message-gid of the first answer; flow 2 the metadata carries GID / GSEQ / GTOTAL, the
    first GID "0", the rest the GID of the first sendMessage response (§17.2).
    Square chats (m…, AUDIT_MAC_SQUARE §11): always flow 1 (0x101d730e8, no request), the same
    upload on /r/g2/m/reqseq with tomid = squareChatMid; a grouped image's meta goes in
    X-Square-Meta (configMap function.square.chatroom.multiple.image.grouping); the server
    creates the message (no SquareService sendMessage). Square threads (t…) are refused.
    Flow 2 audio (_send_mac_audio_flow2, §17.1): only with function.video.transcoding = Y; a
    ".m4a" ≤ 16 kbit/s ≤ 16 kHz as is, else ffmpeg M4A (AAC mono ≤ 16 kHz, ≤ 16 kbit/s / 14000)
    as "l<UUID>.m4a"; one upload on ema, metadata e2eeVersion / SID / DURATION / FILE_SIZE / OID.
    Video with configMap function.video.transcoding = Y (§18, flow 1 and 2): policy
    function.video.transcoding.policy ("k=v,…"; width 960, height 540, bitrate 1.8, audio_bitrate
    96, profile baseline; box at least 640×480); kept when ".mp4" / avc / rates / profile / size
    fit (mac_video_transcode_plan), else ffmpeg re-encodes to "l<UUID>.mp4" (upright, KeepAspectRatio
    into the box, 30 fps, profile / level base 3.1 / main 4.1 / high 4.0, AAC); flow 1 uploads it with
    the original's duration, flow 2 thumbnails the original and sends the output's DURATION / FILE_SIZE.
    Refused when a transcode is needed and the profile maps to @"" (the default "baseline"): the app's
    AVAssetWriterInput throws. Odd output sides are padded to even (4:2:0 H.264 cannot code them).
    Off: audio in flow 2 without transcoding (the app's message has no OID), the refusal above,
    chat_image_quality ≠ 0 ("standard", §13), "send as file".
  * Android: IMAGES (single or a group), FILES (as_file), MP4 / M4A AUDIO (voice messages) and VIDEO
    (flow V1 only, re-encoded with ffmpeg to the app's transcoding targets: send_android_video), flow
    V1 or V2 as the app chooses (x41.a.a(), AndroidClient.media_message_flow): V1 unless the
    getConfigurations flag function.media.message.flow.v2.<type> is "Y" and determineMediaMessageFlow
    answers V2 for the chat (cached per chat for cacheTtlMillis; a failed query fails the message, no
    fallback); Square chats (m… / t…) always V1 on /r/g2/m/reqseq. See ANDROID IMAGE UPLOAD (flow V1),
    ANDROID FLOW V2, ANDROID FILE and ANDROID VOICE / GROUPS below. Content-type of every upload:
    r44.g.a() with Android 14's MimeTypeMap (src/android/mimemap.py, AOSP data). Off:
      video in flow V2   needs LINE_ANDROID_DENSITY_DPI (preview = 240dp in px), else ANDROID_VIDEO_V2_OFF
      image resend       the app copies an image it uploaded before (qk8.c hit → copy.obs); refused
  * Both: the Chrome 3.7.2 attachment preprocessing (src/common/media.py: GPS removal, size
    limits, q0.3 384px preview, video/audio as FILE, MEDIA_CONTENT_INFO) and MEDIA_THUMB_INFO
    have no counterpart in either app. None of that is used here.

DOWNLOAD
  * Mac (AUDIT_MAC_MEDIA.md §1): chat media is fetched through FileTransManager vt+0x328
    (0x102023704, "create download item") or vt+0x1a0 (voice). The item starts empty
    (0x1002a238c → 0x100295724: +0x38 CDN flag 0, +0x40 "?r=" value ""), and nothing on the
    shared-item path writes +0x40 or +0x38 (only vt+0x1a0 / vt+0x1a8 take an explicit "r", and the
    voice download passes ""), so the URL comes from builder 0x1020111bc on the "obs" server
    (type 1, embedded config obs.line-apps.com) WITHOUT any query:
        https://obs.line-apps.com/r/{svc}/{sid}/{oid}{suffix}
      flow      mac_media_flow(): 0x101cf2f18, 2 when e2eeVersion or e2eeMark is 2, else 1
      svc       "talk"; Square chats (m…) "g2" (0x10033b694, AUDIT_MAC_SQUARE §9)
      sid / oid flow 2: SID / OID (0x101d23a88 / 0x101d239c0); flow 1: "m" / message id
      E2EE      sid in emi / emv / ema / emf (0x102013964, FileTransManager vt+0x318)
      suffix    original (vt+0x328 kind, non-E2EE images only, 0x102023950):
                  "/original" when the image's OBS_CONTENT_INFO / MEDIA_CONTENT_INFO category is
                  "original" (0x101d21368 → kind 3), otherwise none (kind 2)
                  video / audio / file: none (kind not applied, 0x10202395c..0x10202399c)
                preview (image only, 0x100271dc4): E2EE → object "{OID}__ud-preview" (0x101d0128c
                  type 1) with no suffix; otherwise kind 50 = "/preview.267x339" (table
                  0x10202fe8c, entry at 0x102030748). Video / file previews: no downloader found,
                  off.
      headers   (0x10200a214) item headers first (X-Talk-Meta, E2EE only: vt+0x320 0x10202313c
                builds it from the message id), Connection: Keep-Alive, X-Line-Access =
                acquireEncryptedAccessToken(2); global User-Agent / X-Line-Application / x-lal
                (CommLib HttpClient table). No Range on a fresh download (item+0x180 = 0).
      decrypt   E2EE only, key = ENC_KM or the decrypted keyMaterial (0x101d23628); the HMAC is
                over 128 KiB chunk hashes only for an "emv" video original (vt+0x320 w4), never
                for a preview (item+0xf8 path).
    DOWNLOAD_URL / PREVIEW_URL: the media info keeps them (0x100273214 → +0xb0, 0x1002732a8 → +0xc8)
    and they are passed as the item URL (+0x88: PREVIEW_URL by the image preview downloader,
    DOWNLOAD_URL via 0x101d21a04); vt+0x188 builds the OBS URL only when it is empty. Such a URL
    gets X-Line-Access only when it is an OBS URL (0x102009210: host = the obs server; a second
    19-entry host table is not decoded, so other hosts get no token here). E2EE decryption and
    X-Talk-Meta still follow the SID.
  * Android: limited to the request forms the APK shows (below).
  Details:
  URL       Mac "%s://%s/r/%s/%s/%s" + "/preview" (0x102011040..0x102011328);
            Android cj8.b.i(): r/talk/m/{id}, r/talk/m/{id}/preview; v41.a: r/talk/{sid}/{oid}.
              non-E2EE   /r/talk/m/{messageId}
              non-E2EE image preview   Android: /r/talk/m/{messageId}/preview.500x500?q=70
                         (xi8.g.b(): RESIZE_IMAGE_OPTION never gives SMALL), "&p=<OBS_POP>" only
                         when the message has OBS_POP
              E2EE       /r/talk/{SID}/{OID}
              E2EE image preview  Android: /r/talk/{SID}/{OID}/ud-preview (p80.y.b(): an
                         OkHttp path segment "ud-preview"). Mac: /r/talk/{SID}/{OID}__ud-preview
                         (see above).
              Video / audio / file previews are off (no evidence for either app).
              "/original" is not used: both apps have it, but when they pick it is not traced;
              the plain path is what both apps request for an image.
  query     Android appends "?p=" + OBS_POP to the non-E2EE URLs (cj8.b.a, OBS_POP read in
            me8.u), except file downloads (jq5.e.d() / fp5.c.b() drop cj8.b.a's result: no "?p=").
            The Mac binary has no "?p=" and no "OBS_POP"; its only query, "?r=", is never set for
            chat media (see above), so Mac downloads carry no query.
  headers   X-Line-Access = acquireEncryptedAccessToken(featureType 2): Mac 0x10200a4c4..a500,
            Android p80.a0 (getOBSEncryptedAccessToken).
            X-Line-Application: Android p80.y.d()/e(). Mac: the CommLib HttpClient global table
            (User-Agent, X-Line-Application, x-lal; AUDIT_MAC_UNKNOWNS §9).
            User-Agent: Android unconfirmed (sent, so that httpx does not send its own).
            Accept-Encoding: Mac adds "gzip, deflate" unless the MIME type of the request path's
            extension is zip / image (0x10120ec10..ecd0, HttpClient+0x468 = the path parsed by
            0x10120a59c); OBS media paths have no such extension, so it is sent.
            Connection: Keep-Alive: Mac downloader 0x10200a400.
            X-Talk-Meta (E2EE media only): Mac builds it in 0x101d0065c and the download error
            path checks for it (0x10200b1bc); Android p80.y.e() adds it only when the message has
            key material. The content differs per app, see talk_meta().
  token     The acquireEncryptedAccessToken reply is "<number>\\x1e<token>": the token is
            everything after the first \\x1e (Mac 0x102023bd4..c34 substr(pos+1); Android
            vd8.b.a() split("\\u001e")[1]). Android refreshes it ttl - clamp(ttl/20, 30, 600) s
            after acquiring. Mac (AUDIT_MAC_UNKNOWNS2 §7): cached per featureType (map at
            this+0x80, getter 0x1020223a0) and dropped only once the server time (SessionManager
            vtable+0x170, epoch seconds: the same clock checkRefreshToken compares with epoch
            seconds) is past the entry's expiry, the number before \\x1e. We have no server time
            here: the local clock stands in (as for the token refresh); a number that is not a
            plausible epoch second keeps the token until OBS answers 401. A failed acquire is not
            retried at once: the app retries after min(5, failures) × 1000 ms (updateAuthToken
            0x102022750); here a new acquire is refused locally inside that delay.
  retries   none. A 401 drops the cached token and raises; nothing is resent automatically.
  HTTP      HTTP/1.1 (Android default.json: obs "protocol": "http", legy "http2"; the Mac stack
            for OBS is not traced).

Media crypto (HKDF "FileEncryption", AES-CTR, HMAC-SHA256) is local only; "FileEncryption" is in
the Mac's E2EEUtil (0x1013b098c).

ANDROID IMAGE UPLOAD (flow V1, jp.naver.line.android 26.19.0)
  dispatch  kk8.h0.b(): x41.a.a(IMAGE, chat) → V1 → pk8.a0 → h51.u (flow V1) → h51.d.c() → h51.u.i()
            → h51.z.a()/b() → h44.a.k() → n44.i.b() → v44.r → s44.b (HttpsURLConnection).
            The app does not call sendMessage: the server creates the message from the upload
            and its x-obs-oid becomes the message id (v44.r.g(), h51.z.b(), pk8.q.run()).
  URL       POST https://obs.line-apps.com/r/talk/m/reqseq (h51.a0.c(); "g2" for Square chats,
            which are not supported here). HTTP/1.1, body = the file bytes (no multipart).
  params    w44.a.a(f54.e) into r44.g's HashMap, then n44.i.b() adds "range" (r44.g.c(0, size)):
              ver "1.0" (f54.e default, flag 1127), name "<localId>" or "<localId>.original"
              (pk8.a0: the stored file's name, s41.i.a()), cat "original" only for the original
              (c0367c.d), quality = the image setting's quality (h51.s → c1.a().b(), 70 by
              default), type "IMAGE" (enum name), tomid = chat mid, oid "reqseq",
              reqseq = String(localId), range "bytes 0-<size-1>/<size>"; userid / lang / attr /
              duration are null and org.json drops null values. JSONObject (Android: insertion
              ordered) is filled in Java HashMap iteration order; Base64 NO_WRAP.
  headers   in this order (v44.r.m(), t44.d.g(), t44.d.e()): x-obs-params, content-type
            (r44.g.a(): the name has no MimeTypeMap extension → type IMAGE → "image/jpeg"),
            accept "*/*", connection "keep-alive", cache-control "no-cache", x-lal, x-line-access
            (vd8.c: the OBS_GENERAL (2) encrypted token), x-line-application, user-agent. No
            X-Talk-Meta (xi8.c.a(): only for silent sending / multi-image groups), no X-Line-Mid
            (that is h51.x, OBS copy only). Content-Length is the file size.
  answer    200 / 201 (v44.r.k()). 401: the OBS token is dropped (f68.a.b() → vd8.c.a()) and
            h51.z.b() uploads once more with a new token; nothing else is retried (h44.a.k()
            passes retry = FALSE to v44.f.i()).
  localId   the chat_history row id of the message (the same counter as sendMessage's seq).
            It comes from the client's next_local_message_id(); without it sending is off.
  image     s41.g.e(): standard = s41.g.t(): pixel budget maxDim² (zj8.a Medium 1280 / quality 70,
            "function.media.image_medium" not fetched), decode with inSampleSize
            2^ceil(log4(w*h / (budget*4))) (gf8.r.c), scale q() (float math, each side ≤ 8196),
            rotate by EXIF Orientation 3 / 6 / 8 (s41.g.c(); others 0), JPEG at that quality, no
            EXIF. Original = s41.g.e() case 2: jpeg / png / gif / bmp (l51.c) copied as they are,
            then nf8.a.a() clears 38 tags (DateTime*, SubSec*, every GPS tag) with ExifInterface;
            other formats decoded, rotated and re-encoded as JPEG at the quality, unscaled.
            No thumbnail is uploaded in flow V1 (only h51.u.h(), flow V2, sends file2).
  size      no limit was found in the app for images; none is applied here.

ANDROID FLOW V2 (E2EE OBS image, pk8.w → h51.u.h() → h51.m.b(), then kk8.e4 sendMessage)
  condition the flow V2 answer above; the message must go encrypted (lh8.c.b(): E2EE_ENABLE from
            getSettings and function.e2ee == "Y", and the chat's negotiation allows IMAGE). The app
            would otherwise send it in plain text with ENC_KM in it; here the send stops (before the
            upload when that is already known).
  key       32 random bytes (a54.d.f()), for the main file and the preview; encrypt_media()
            (HKDF "FileEncryption", AES-CTR, HMAC over the whole ciphertext, +32 bytes).
  main      POST /r/talk/emi/reqid-<UUID> (h51.a0.d(), h51.i.a()), HTTP/1.1 raw body; x-obs-params
            {"ver":"2.0","name":"<localId>[.original]","type":"FILE","range":"bytes 0-(n-1)/n"}
            in HashMap order (n = encrypted length; n44.i.b() adds range for every upload);
            content-type "" (r44.g.a(): FILE without a known extension); headers as V1, no
            X-Talk-Meta. Answer 200 / 201 with x-obs-oid (missing: the send stops).
  preview   s41.g.g() thumbnail of the source image (≤ 250000 pixels, white background, EXIF
            rotation, JPEG 80), same key, POST /r/talk/emi/<OID>__ud-preview, name
            "<localId>.thumb".
  retries   main file and preview: one more upload after a 401 with a new token (h51.m.c()).
  message   /S4 sendMessage with seq = the local message id (kk8.e4: super((int) iVar.a), the
            same id as the upload name): contentType IMAGE, hasContent, contentMetadata in the
            order of the message's eh8.b map: [PREMIUM_MUTE_MESSAGE "false"], NOTIFICATION_DISABLED
            "null", [MEDIA_CONTENT_INFO for the original (jk8.p1.m())], ENC_KM, OID, SID "emi",
            FILE_SIZE (stored plain size); E2EE body {"keyMaterial": ENC_KM} (org.json), ENC_KM
            removed, e2eeVersion added.
            NOTIFICATION_DISABLED: jk8.m1.a(bVar, ne8.f.NONE) puts String.valueOf(null) = "null"
            (ne8.f.NONE.toMetaDataValue() is null); the premium branch (xv1.e.a(): configuration
            function.premium.common.service and .mute_message both "Y") first puts
            PREMIUM_MUTE_MESSAGE String.valueOf(false). The same in-memory hi8.i goes to kk8.e4
            (jk8.p1.l() → new p1.c([iVar]) → pk8.w → p1.c.a() → p1.j(iVar)), with no database
            round trip, and kk8.e4.k() only drops null / "" values: "null" is sent.
  not done  OBS copy (copy.obs for a resent file), multi-image groups.

ANDROID FILE (flow V2; j1.f → jk8.p1 → kk8.h0.b() d.c → pk8.e → h51.r(V2).h() → h51.m(FILE).b())
  whitelist jk8.p1: the extension (after the last ".", "" without one, lower case) must be in
            function.file.extension.whitelist split on "," plus "" for non-Square chats (nh5.e0.a);
            otherwise w41.a and nothing is sent. Without a configuration only names with no
            extension pass.
  flow      kk8.h0.b() asks x41.a.a(i51.b.VIDEO, chat) for a SingleFile (d.c): the VIDEO flag
            function.media.message.flow.v2.video and flowMap[VIDEO], not the FILE ones (the
            jadx fallback output shows sget-object i51.b.VIDEO there). V1 → pk8.f, V2 → pk8.e.
  V1        pk8.f → h51.r.i(): POST /r/{talk|g2}/m/reqseq, params {ver 1.0, name = the original file
            name, type FILE, tomid, oid reqseq, reqseq, range}, content-type MimeTypeMap of the name's
            last "." part (else ""); the server creates the message (FILE_NAME from the name).
  local     metadata at creation: FILE_NAME = the display name (of8.b.a()), FILE_SIZE = its size;
            no NOTIFICATION_DISABLED (no jk8.m1 call for files). The copy is stored as "<localId>"
            (s41.i.a(): FILE → the id, no extension). Larger than 1 GiB → fails locally (pk8.e).
  main      POST /r/talk/emf/reqid-<UUID>, name "<localId>", content-type "" (no MimeTypeMap
            extension, type FILE), no preview, no hash (only VIDEO uses the chunk hasher); retry
            once on 401.
  message   seq = local id; contentType FILE (14), hasContent false; metadata FILE_NAME,
            FILE_SIZE (stored length), ENC_KM, OID, SID "emf" (p1.c.a(): FILE_SIZE keeps its
            place); E2EE body {"keyMaterial": ENC_KM, "fileName": FILE_NAME} (mk8.a); ENC_KM /
            FILE_NAME removed → FILE_SIZE, OID, SID, e2eeVersion.

ANDROID VOICE (an audio file shared to LINE: intent audio/* → qa8.g / jp5.f VOICE → j1.a, duration 0)
  duration  jk8.p1.a.a(): MediaPlayer.getDuration() → DURATION; reproduced for plain MP4 / M4A from
            AOSP 14 MPEG4Extractor / GenericSource / NuPlayerDriver (mp4_audio_info)
  stored    "voice_<id>.aac": lr8.a qt-faststart, or the file unchanged when it returns false
  V1 / V2   h51.b: /r/{talk|g2}/m/reqseq {…, type AUDIO, duration} or /r/talk/ema/… + sendMessage
            AUDIO {DURATION, ENC_KM, OID, SID "ema", FILE_SIZE}; content-type audio/aac.

ANDROID GROUPS (j1.o → kk8.h0.b() d.a; NativeMedia.send_android_images)
  V1 pk8.p  sequential uploads with X-Talk-Meta {GID "0"|gid, GTOTAL, GSEQ} (X-Square-Meta in Square);
            gid = the first answer's x-line-message-gid (missing → the rest fails)
  V2 pk8.o  per image upload + preview + sendMessage with GID / GSEQ / GTOTAL (GID "0", then the
            first answer's contentMetadata GID)
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac as _hmac
import json
import os
import re
import struct
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config

if TYPE_CHECKING:
    from .client import NativeClient

OBS_BASE = "https://obs.line-apps.com"
OBS_HOST = urlsplit(OBS_BASE).hostname
MEDIA_CONTENT_TYPES = {1: "image", 2: "video", 3: "audio", 14: "file"}
CHUNK = 131072


# Mac OBS token (see the module doc): acquire retry delay min(5, n) s (0x1058373dc = 5); the expiry
# is taken as epoch seconds only inside this range (2001-09 .. 2286-11), otherwise kept until 401.
MAC_TOKEN_RETRY_MAX_S = 5
MAC_EPOCH_MIN, MAC_EPOCH_MAX = 10 ** 9, 10 ** 10 - 1


class MediaUnsupported(NotImplementedError):
    """A media operation that is switched off because the app's behaviour is not confirmed."""


class MediaFlowFailed(RuntimeError):
    """determineMediaMessageFlow failed: the Mac app fails the media message (no flow-1 fallback)."""


# ChatServiceImpl 0x101d73478: configMap flag per content type (string table 0x105822d20..)
MAC_FLOW_FLAGS = {1: "function.media.message.flow.v2.image", 2: "function.media.message.flow.v2.video",
                  3: "function.media.message.flow.v2.audio", 14: "function.media.message.flow.v2.file"}


SEND_DISABLED = {
    "mac": ("LINE for Mac: images (single or as a group, flow 1 and 2), files (flow 1 and 2), "
            "video (flow 1 and 2) and audio (flow 1; flow 2 when the server asks for transcoding) are sent as the "
            "app classifies them (MediaCheck; containers outside MP4 / MOV / M4A, flow-2 video and flow-2 audio "
            "need ffmpeg / ffprobe; so does video when the server asks for transcoding, re-encoded like the app's export). "
            "Square chats (m…) always use flow 1 (upload on /r/g2/m/reqseq, AUDIT_MAC_SQUARE §11). "
            "Off: flow-2 audio without transcoding (the app's message has no OID), video transcoding with the "
            "default policy profile (the app's export throws), Square threads (t…) and standard quality "
            "(AUDIT_MAC_MEDIA §10–§18)."),
    "android": ("LINE for Android: images (single or as a group, flow V1 or V2), files (as_file=True, V1 / V2), "
                "MP4 / M4A audio as voice messages and videos (re-encoded with ffmpeg to the app's "
                "transcoding targets; flow V1, or V2 when LINE_ANDROID_DENSITY_DPI is set for the 240dp preview) are "
                "sent, as the app chooses the flow. Without it, videos in flow V2 are refused (ANDROID_VIDEO_V2_OFF)."),
}


def _platform(client) -> str:
    device = getattr(client, "device", None)
    return "android" if getattr(device, "name", None) == "android" else "mac"


# ── media crypto (local) ──

def _keys(km_b64: str) -> tuple[bytes, bytes, bytes]:
    okm = HKDF(hashes.SHA256(), 76, salt=b"", info=b"FileEncryption").derive(base64.b64decode(km_b64))
    return okm[:32], okm[32:64], okm[64:]


def encrypt_media(data: bytes, km_b64: str, is_video: bool = False) -> bytes:
    enc, mac, nonce = _keys(km_b64)
    e = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\0\0\0\0")).encryptor()
    ct = e.update(data) + e.finalize()
    signed = b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK)) if is_video else ct
    return ct + _hmac.new(mac, signed, hashlib.sha256).digest()


def decrypt_media(blob: bytes, km_b64: str, is_video: bool = False) -> bytes:
    enc, mac, nonce = _keys(km_b64)
    if len(blob) < 32:
        raise ValueError("media blob too short")
    ct, tag = blob[:-32], blob[-32:]
    signed = b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK)) if is_video else ct
    if not _hmac.compare_digest(_hmac.new(mac, signed, hashlib.sha256).digest(), tag):
        raise ValueError("E2EE_HMAC_NOT_MATCHED: media integrity check failed")
    d = Cipher(algorithms.AES(enc), modes.CTR(nonce + b"\0\0\0\0")).decryptor()
    return d.update(ct) + d.finalize()


# ── X-Talk-Meta ──

def _tbinary_field(ftype: int, fid: int) -> bytes:
    return struct.pack(">bh", ftype, fid)


def talk_meta(message_id: str, platform: str = "mac") -> str:
    """X-Talk-Meta = base64(JSON {"message": base64(TBinaryProtocol Message)}).

    mac      Message with only id (4) set: 0x101d0065c sets "id" on an empty message object,
             0x102a69404 copies only keys that are present, and Message::write (0x10284c288)
             writes a field only when its isset flag is on. nlohmann JSON (no "/" escaping).
    android  u41.a.a(): new nd() with d = id, written by nd's standard scheme (jm8.nd$a), which
             always writes 5 createdTime (i64), 6 deliveredTime (i64), 14 hasContent (bool),
             19 sessionId (byte) and 27 reactions (the constructor sets an empty list); org.json
             escapes "/" as "\\/"; Base64 NO_WRAP.
    """
    mid = str(message_id).encode()
    buf = _tbinary_field(11, 4) + struct.pack(">i", len(mid)) + mid
    if platform == "android":
        buf += (_tbinary_field(10, 5) + struct.pack(">q", 0)
                + _tbinary_field(10, 6) + struct.pack(">q", 0)
                + _tbinary_field(2, 14) + b"\x00"
                + _tbinary_field(3, 19) + b"\x00"
                + _tbinary_field(15, 27) + struct.pack(">bi", 12, 0))
    buf += b"\x00"
    inner = base64.b64encode(buf).decode()
    text = json.dumps({"message": inner}, separators=(",", ":"))
    if platform == "android":
        text = text.replace("/", "\\/")
    return base64.b64encode(text.encode()).decode()


# ── OBS token ──

def parse_obs_token(raw) -> tuple[int | None, str]:
    """acquireEncryptedAccessToken reply "<number>\\x1e<token>" → (number or None, token).
    The token is everything after the first \\x1e (no further splitting)."""
    if not isinstance(raw, str) or "\x1e" not in raw:
        raise RuntimeError(f"unexpected acquireEncryptedAccessToken response: {str(raw)[:60]!r}")
    head, _, token = raw.partition("\x1e")
    if not token:
        raise RuntimeError("acquireEncryptedAccessToken returned an empty token")
    head = head.strip()
    return (int(head) if head.isdigit() else None), token


def android_token_lifetime(ttl: int) -> float:
    """vd8.b.a(): usable for ttl - clamp(ttl / 20, 30, 600) seconds."""
    return ttl - min(max(ttl / 20, 30), 600)


# ── paths ──

MAC_VOICE_SID = "ema"
MAC_SVC = "talk"                                     # 0x10033b694 (non-Square chats)
MAC_SQUARE_SVC = "g2"                                # 0x10033b694: isSquareChat(chatId) → "g2" (0x103b6fd85)
MAC_LEGACY_SID = "m"                                 # 0x101d23a88 default (0x10582129e)
MAC_E2EE_SIDS = ("emi", "emv", "ema", "emf")         # 0x102013964 (FileTransManager vt+0x318)
MAC_IMAGE_PREVIEW = "/preview.267x339"               # URL kind 50 (0x102030748)
MAC_ORIGINAL = "/original"                           # URL kind 3 (0x1020113a0)


def _as_int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def mac_media_flow(meta: dict) -> int:
    """0x101cf2f18: 2 when contentMetadata e2eeVersion or e2eeMark is 2 (Variant toInt), else 1."""
    return 2 if 2 in (_as_int(meta.get("e2eeVersion")), _as_int(meta.get("e2eeMark"))) else 1


def _mac_content_info_original(meta: dict) -> bool:
    """0x101d21368: content info (0x101d20c04: OBS_CONTENT_INFO, else MEDIA_CONTENT_INFO) has
    category "original"."""
    raw = meta.get("OBS_CONTENT_INFO") if "OBS_CONTENT_INFO" in meta else meta.get("MEDIA_CONTENT_INFO")
    try:
        info = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        return False
    return isinstance(info, dict) and info.get("category") == "original"


def _mac_is_square(chat_id) -> bool:
    """isSquareChat 0x101ce785c: mid type (first letter, 0x101cd5d00) m → Square chat."""
    return isinstance(chat_id, str) and chat_id[:1].lower() == "m"


def mac_download_target(message: dict, preview: bool = False) -> tuple[str, str, bool]:
    """LINE for Mac chat media download → (path, sid, encrypted). See the module doc (DOWNLOAD)."""
    meta = message.get("contentMetadata") or {}
    ct = message.get("contentType")
    if mac_media_flow(meta) == 2:
        sid, oid = meta.get("SID"), meta.get("OID")
        if not sid or not oid:
            raise ValueError("encrypted (flow 2) media message without SID / OID")
    else:
        sid, oid = MAC_LEGACY_SID, message.get("id")
        if not oid:
            raise ValueError("media message without an id")
    encrypted = sid in MAC_E2EE_SIDS
    # the media info's svc (+0xe0) is 0x10033b694(chatId 0x101ce5464): isSquareChat (0x101ce785c)
    # → "g2", else "talk" (csel at 0x10033b70c; make image media info 0x1002734a0 and the other
    # media managers call it the same way)
    svc = MAC_SQUARE_SVC if _mac_is_square(message.get("to")) else MAC_SVC
    base = f"/r/{svc}/{sid}/{oid}"
    if preview:
        if ct != 1:
            # AUDIT_MAC_MEDIA §14: the chat thumbnail downloader 0x100271dc4 asks for content type 1
            # only (0x10027216c → 0x101d0128c) and the download item gets a URL kind only for a
            # non-E2EE image (0x102023934..0x10202399c); the app has no video / file preview request
            raise MediaUnsupported(
                "LINE for Mac never downloads a preview of a video, audio or file message (its only chat "
                "thumbnail downloader, 0x100271dc4, is for images), so none is requested; open the original "
                "instead")
        return (base + "__ud-preview" if encrypted else base + MAC_IMAGE_PREVIEW), sid, encrypted
    if not encrypted and ct == 1 and _mac_content_info_original(meta):
        return base + MAC_ORIGINAL, sid, encrypted
    return base, sid, encrypted


def mac_media_path(message: dict, preview: bool = False) -> str:
    return mac_download_target(message, preview)[0]


def media_path(message: dict, preview: bool = False, platform: str = "mac") -> str:
    if platform != "android":
        return mac_media_path(message, preview)
    meta = message.get("contentMetadata") or {}
    ct = message.get("contentType")
    if meta.get("e2eeVersion") and meta.get("ENC_KM"):
        sid, oid = meta.get("SID"), meta.get("OID")
        if not sid or not oid:
            raise ValueError("encrypted media message without SID / OID")
        if not preview:
            return f"/r/talk/{sid}/{oid}"
        if platform == "android" and ct in (1, 2):
            # p80.y.a(f0.a) with the message's E2EE info (fi1.a.c): b(MESSAGE_IMAGE_THUMB, …) →
            # v41.a.a(sid, oid) + "ud-preview"; videos (ne8.g$v → rj1.d / i03.n) build the same f0.a
            return f"/r/talk/{sid}/{oid}/ud-preview"
        raise MediaUnsupported(
            "the preview of encrypted media is disabled here"
            + (" for LINE for Mac (the download path is not confirmed in the app)" if platform != "android"
               else " except for images and videos (the app builds thumbnails only for those, p80.f0.a)")
            + "; open the original instead")
    if preview and ct not in (1, 2):
        raise MediaUnsupported("previews exist only for images and videos: LINE for Android builds thumbnail "
                               "requests (p80.f0.a / xi8.g) only for image and video messages, none for "
                               "audio or files; open the original instead")
    pop = meta.get("OBS_POP")
    path = f"/r/talk/m/{message['id']}"
    if preview:
        # image and video thumbnails alike (p80.f0.a from rj1.d / i03.n for ne8.g$v videos, p80.y.a →
        # xi8.g.b()): cj8.b.d(...) + ".500x500?q=70" (RESIZE_IMAGE_OPTION gives NORMAL / LARGE, never
        # SMALL), then cj8.b.a(url, OBS_POP) adds "&p=<OBS_POP>" only when OBS_POP is set
        return path + "/preview.500x500?q=70" + (f"&p={pop}" if pop else "")
    if ct == 14:
        # file download (jq5.e.d() + fp5.c.b()): the result of cj8.b.a(strI, str5) is discarded,
        # so the request has no "?p="
        return path
    if ct == 1:
        # image viewer (classes4 p80.y, `p` branch): cj8.b.a(cj8.b.d(false, false, id), null), so
        # no "?p=" either (AUDIT_USER_ACTIONS §5)
        return path
    if pop:
        path += f"?p={pop}"
    return path


def _new_http() -> httpx.Client:
    """HTTP/1.1, and none of httpx's default headers (Accept, Accept-Encoding, Connection,
    User-Agent): every header sent is set explicitly per request."""
    http = httpx.Client(http2=False, timeout=120)
    for name in list(http.headers.keys()):
        http.headers.pop(name, None)
    return http


# ── Android flow V1 image upload: request pieces ──

ANDROID_V1_UPLOAD_PATH = "/r/talk/m/reqseq"        # h51.a0.c(), normal (non-Square) chats
ANDROID_IMAGE_MEDIUM = (1280, 70)                  # zj8.a.b: Medium(maxDimension, quality)
ANDROID_MAX_SIDE = 8196                            # s41.g.q()
ANDROID_UPLOAD_OK = (200, 201)                     # v44.r.k()
# nf8.a.b: the 38 tags ExifInterface.setAttribute(tag, null) clears before saving
EXIF_PRIVATE_TAGS = (
    "DateTime", "DateTimeOriginal", "DateTimeDigitized", "SubSecTime", "SubSecTimeOriginal",
    "SubSecTimeDigitized", "GPSVersionID", "GPSLatitudeRef", "GPSLatitude", "GPSLongitudeRef",
    "GPSLongitude", "GPSAltitudeRef", "GPSAltitude", "GPSTimeStamp", "GPSSatellites", "GPSStatus",
    "GPSMeasureMode", "GPSDOP", "GPSSpeedRef", "GPSSpeed", "GPSTrackRef", "GPSTrack",
    "GPSImgDirectionRef", "GPSImgDirection", "GPSMapDatum", "GPSDestLatitudeRef", "GPSDestLatitude",
    "GPSDestLongitudeRef", "GPSDestLongitude", "GPSDestBearingRef", "GPSDestBearing",
    "GPSDestDistanceRef", "GPSDestDistance", "GPSProcessingMethod", "GPSAreaInformation",
    "GPSDateStamp", "GPSDifferential", "GPSHPositioningError")
# their TIFF tag ids: DateTime in IFD0 / IFD1, the date / subsec tags in the Exif IFD, GPS 0..31
_EXIF_DATE_TAGS = {0x0132}
_EXIF_SUB_TAGS = {0x9003, 0x9004, 0x9290, 0x9291, 0x9292}
_GPS_TAGS = set(range(0x00, 0x20))
_EXIF_IFD_POINTER, _GPS_IFD_POINTER = 0x8769, 0x8825


def java_string_hash(s: str) -> int:
    """java.lang.String.hashCode() (UTF-16 code units, 32-bit signed)."""
    h = 0
    for unit in struct.unpack(f"<{len(s.encode('utf-16-le')) // 2}H", s.encode("utf-16-le")):
        h = (31 * h + unit) & 0xFFFFFFFF
    return h - (1 << 32) if h & 0x80000000 else h


def java_hash_order(items: list, hash_fn) -> list:
    """Iteration order of a java.util.HashMap / HashSet filled with `items` in this order, each
    item's hashCode() given by `hash_fn` (default capacity 16, load factor 0.75, resize when the
    size exceeds the threshold; equal items keep their slot). A bucket that would reach 8 entries
    (treeified / resized in Java) is refused rather than guessed."""
    cap, out = 16, []
    for k in items:
        if k not in out:
            out.append(k)
            if len(out) > cap * 3 // 4:
                cap *= 2

    def bucket(k):
        h = hash_fn(k) & 0xFFFFFFFF
        return (h ^ (h >> 16)) & (cap - 1)
    buckets = collections.Counter(bucket(k) for k in out)
    if buckets and max(buckets.values()) >= 8:
        raise ValueError("HashMap bucket with 8 or more entries: iteration order not modelled")
    # within a bucket the entries keep insertion order (resize splits buckets preserving it)
    return sorted(out, key=lambda k: (bucket(k), out.index(k)))


def java_hashmap_order(keys: list[str]) -> list[str]:
    """java_hash_order for String keys (String.hashCode())."""
    return java_hash_order(keys, java_string_hash)


def java_list_hash(values: list) -> int:
    """java.util.List.hashCode() of [Boolean / String / Integer …] (AbstractList: 31 * h + e)."""
    h = 1
    for v in values:
        if v is True:
            e = 1231
        elif v is False:
            e = 1237
        elif isinstance(v, str):
            e = java_string_hash(v)
        elif v is None:
            e = 0
        else:
            e = int(v)
        h = (31 * h + e) & 0xFFFFFFFF
    return h - (1 << 32) if h & 0x80000000 else h


def org_json_string(s: str) -> str:
    """org.json (Android JSONStringer) quoting: escapes " \\ / and control characters."""
    out = ['"']
    for ch in s:
        if ch in '"\\/':
            out.append("\\" + ch)
        elif ch in "\t\b\n\r\f":
            out.append({"\t": "\\t", "\b": "\\b", "\n": "\\n", "\r": "\\r", "\f": "\\f"}[ch])
        elif ord(ch) <= 0x1F or ch in "  ":
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out + ['"'])


def android_obs_params(entries: list[tuple[str, str | None]]) -> str:
    """r44.g.d().toString(): the HashMap's entries (puts in `entries` order, null values included
    in the map) copied into a JSONObject in HashMap order; JSONObject.put(k, null) drops a key."""
    values = dict(entries)
    order = java_hashmap_order([k for k, _ in entries])
    return "{" + ",".join(f"{org_json_string(k)}:{org_json_string(values[k])}"
                          for k in order if values[k] is not None) + "}"


# ── OBS copy of an image this install uploaded before (qk8.c, h51.v / h51.h) ──

ANDROID_OBS_V1_TABLE = "message_content_obs_id_cache"           # rk8.f (flow V1)
ANDROID_OBS_V2_TABLE = "message_content_encryption_cache"       # rk8.c (flow V2)
ANDROID_COPY_TIMEOUT_S = 120.0                                  # t44.a.g: POST, read timeout 120000


def _hex(b: bytes) -> str:
    """eb5.x.e(): joinToString("") of String.format("%02x", byte) (qk8.a case 0)."""
    return "".join("%02x" % x for x in b)


def android_sampled_hash(data: bytes) -> str | None:
    """eb5.x.d(file) (jadx fallback of classes8): empty file → null; under 64 bytes → the hex of all
    bytes; otherwise 10 single bytes read as unsigned ints and appended in decimal, each read
    followed by skipBytes((int)(len / 10) - 1), i.e. the bytes at k * (len / 10), k = 0..9; the
    file length (decimal) is appended in both cases."""
    n = len(data)
    if n == 0:
        return None
    if n < 64:
        return _hex(data) + str(n)
    step = n // 10
    return "".join(str(data[k * step]) for k in range(10)) + str(n)


def android_file_hash(data: bytes) -> str:
    """eb5.x.c(file) as the bytecode runs it: every block goes into an MD5 and a SHA256 digest, but
    the result calls digest() on the MD5 object twice (the second time it is the MD5 of nothing)
    and never reads the SHA256 one: hex(MD5(file)) + hex(MD5("")) + length."""
    return hashlib.md5(data).hexdigest() + hashlib.md5(b"").hexdigest() + str(len(data))


def _org_json_object(pairs) -> str:
    return "{" + ",".join(f"{org_json_string(k)}:{org_json_string(v)}" for k, v in pairs) + "}"


def android_copy_body(svc: str, sid: str, oid: str, src_headers, src_params, dst_headers,
                      dst_params) -> str:
    """m44.a.a(f54.d).toString() (jd4 m44/a.java:18-56), Android org.json (insertion order, "/" →
    "\\/"): {"src": {svcCode, sid, oid, "relay": {headers, params, commonHeaders}}, "dst":
    {"relay": {headers, params, commonHeaders}}, "options": {}}. commonHeaders is ["x-real-ip"] on
    both sides (h51.h.b / h51.x.a); flag 3584 leaves requestImageSize / requestVideoInfo /
    encodeIfRequired null, so options is empty."""
    common = '["x-real-ip"]'

    def relay(h, p):
        return ('{"headers":' + _org_json_object(h) + ',"params":' + _org_json_object(p)
                + ',"commonHeaders":' + common + "}")
    return ('{"src":{"svcCode":' + org_json_string(svc) + ',"sid":' + org_json_string(sid) + ',"oid":'
            + org_json_string(oid) + ',"relay":' + relay(src_headers, src_params) + '},"dst":{"relay":'
            + relay(dst_headers, dst_params) + '},"options":{}}')


def android_copy_headers(body_len: int, *, token: str, app: str, ua: str,
                         meta: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    """The request s44.c.S() sends on the legy OkHttpClient, in order:
      t44.d.C0558d: content-type application/json; f(): connection close, x-obs-channeltype legy,
      x-obs-host (OBS host); e(map, true): the caller's map (X-Talk-Meta …), x-line-access (OBS
      token), x-line-application, user-agent. No bb0.h tag is set, so bb0.h$b adds nothing.
      BridgeInterceptor: Content-Type re-set from the body (moves to the end), Content-Length,
      Accept-Encoding gzip; HTTP/2 drops connection."""
    return [
        ("x-obs-channeltype", "legy"),
        ("x-obs-host", OBS_HOST),
        *[(k.lower(), v) for k, v in (meta or [])],
        ("x-line-access", token),
        ("x-line-application", app),
        ("user-agent", ua),
        ("content-type", "application/json"),
        ("content-length", str(body_len)),
        ("accept-encoding", "gzip"),
    ]


class _CopyFallback(Exception):
    """h51.d.c(): the copy failed in a way after which the app uploads the file instead."""


def android_v1_image_params(name: str, chat_mid: str, local_id: int, quality: int, original: bool,
                            size: int) -> list[tuple[str, str | None]]:
    """The puts of r44.g() + w44.a.a(f54.e from h51.u.i()) + r44.g.c(0, size), in order."""
    return [
        ("ver", "1.0"),                                # r44.g(): put("ver", "1.0")
        ("ver", "1.0"),                                # w44.a.a(): f54.e.a (flag 1127 → default)
        ("userid", None),
        ("name", name),
        ("lang", None),
        ("cat", "original" if original else None),
        ("quality", str(int(quality))),
        ("type", "IMAGE"),                             # e54.b.IMAGE.toString() = enum name
        ("tomid", chat_mid),
        ("oid", "reqseq"),                             # reqSeq present → oid "reqseq" + reqseq
        ("reqseq", str(int(local_id))),
        ("range", f"bytes 0-{size - 1}/{size}"),       # n44.i.b(): rVar.g.c(j = 0, rVar.f = size)
    ]


def android_upload_headers(params_json: str, content_type: str, *, lal: str, token: str, app: str,
                           ua: str, meta: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    """v44.r.m() + t44.d.g() + t44.d.e(map, z = true), in insertion order. `meta`: the caller's map
    (xi8.c.a(): "X-Talk-Meta" / "X-Square-Meta", name as given), copied by t44.d.e() before
    x-line-access."""
    return [
        ("x-obs-params", base64.b64encode(params_json.encode("utf-8")).decode()),
        ("content-type", content_type),
        ("accept", "*/*"),
        ("connection", "keep-alive"),
        ("cache-control", "no-cache"),
        ("x-lal", lal),
        *(meta or []),
        ("x-line-access", token),
        ("x-line-application", app),
        ("user-agent", ua),
    ]


def _tbinary_string(v: str) -> bytes:
    b = v.encode()
    return struct.pack(">i", len(b)) + b


def android_group_meta(gid: str, total: int, seq: int, square: bool = False) -> list[tuple[str, str]]:
    """xi8.c.a(isSquare, new xi8.h(gid, total, seq), NONE) for a multi-image upload: a LinkedHashMap
    {GID, GTOTAL, GSEQ} (q0.i) set as contentMetadata of new nd(), TBinary written (fields 5, 6, 14,
    18, 19, 27 as u41.a / talk_meta()), JSON {"message": base64} (org.json: "/" → "\\/"), base64
    NO_WRAP; header "X-Square-Meta" for Square chats, else "X-Talk-Meta"."""
    entries = [("GID", str(gid)), ("GTOTAL", str(int(total))), ("GSEQ", str(int(seq)))]
    buf = (_tbinary_field(10, 5) + struct.pack(">q", 0) + _tbinary_field(10, 6) + struct.pack(">q", 0)
           + _tbinary_field(2, 14) + b"\x00"
           + _tbinary_field(13, 18) + struct.pack(">bbi", 11, 11, len(entries))
           + b"".join(_tbinary_string(k) + _tbinary_string(v) for k, v in entries)
           + _tbinary_field(3, 19) + b"\x00"
           + _tbinary_field(15, 27) + struct.pack(">bi", 12, 0) + b"\x00")
    text = json.dumps({"message": base64.b64encode(buf).decode()}, separators=(",", ":")).replace("/", "\\/")
    return [("X-Square-Meta" if square else "X-Talk-Meta", base64.b64encode(text.encode()).decode())]


def android_is_square(chat_mid: str) -> bool:
    """SquareChatUtils.b(): toType SQUARE_CHAT ('m') or SQUARE_THREAD ('t') (yk8.a.e())."""
    return bool(chat_mid) and chat_mid[:1] in ("m", "t")


def android_v1_upload_path(chat_mid: str) -> str:
    """h51.a0.c(): /r/{g2 for Square, else talk}/m/reqseq."""
    return f"/r/{'g2' if android_is_square(chat_mid) else 'talk'}/m/reqseq"


def android_v1_audio_params(name: str, chat_mid: str, local_id: int, duration_ms: int,
                            size: int) -> list[tuple[str, str | None]]:
    """h51.b.i(): new f54.e(null → "1.0", null, null, "voice_<id>.aac", AUDIO, null, tomid, reqseq,
    duration, null, 6375) through w44.a.a() (AUDIO puts duration) and n44.i.b() (range)."""
    return [
        ("ver", "1.0"), ("ver", "1.0"), ("userid", None), ("name", name), ("lang", None), ("cat", None),
        ("type", "AUDIO"), ("tomid", chat_mid), ("duration", str(int(duration_ms))), ("oid", "reqseq"),
        ("reqseq", str(int(local_id))), ("range", f"bytes 0-{size - 1}/{size}"),
    ]


# ── Android video (flow V1): h51.f0.a() transcoding to f87.l.g()'s targets (AUDIT_MEDIA_SEND §12) ──
#
# The app always re-encodes a picked video (MediaCodec, f87.h / f87.c) before the upload. Here ffmpeg
# (libx264 + AAC) stands in for MediaCodec; what the server sees follows the app's rules: the
# policy targets, the f87.l.g() output size, no rotation, lr8.a progressive layout (qt_faststart),
# the 200 MB limit, the "<UUID>.mp4" upload with type VIDEO and the original's duration. The H.264
# level / rate control are the device encoder's choice in the app (baseline level 3.1 here). No
# duration limit is applied: none was found in the APK.

ANDROID_VIDEO_POLICY_KEY = "function.video.transcoding.policy"   # settings.d:206 → v97.b.a()
ANDROID_VIDEO_MAX_BYTES = 209715200            # i51.a.AbstractC0365a.C0366a: larger → the message fails
ANDROID_VIDEO_AUDIO_MAX = (96000, 48000, 2)    # l97.a: AAC max bitrate / sample rate / channels
ANDROID_VIDEO_TOOL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")

ANDROID_VIDEO_V2_OFF = (
    "LINE for Android chose flow V2 (E2EE, /r/talk/emv) for this chat's video, which is not sent: the "
    "message needs a preview (<OID>__ud-preview) made by ThumbnailUtils.createVideoThumbnail at "
    "getDimensionPixelSize(chat_ui_row_message_image_max_width = 240dp) pixels, a size that depends on "
    "the device's screen density. This client sends no density to LINE and the APK cannot decide it: set "
    "LINE_ANDROID_DENSITY_DPI (DisplayMetrics.densityDpi of the presented device) to send flow V2 videos, "
    "or send it as a file (as_file=True) instead.")


def _java_int(x: float) -> int:
    """Java's (int) cast of a double: NaN → 0, saturating at the int range."""
    if x != x:
        return 0
    return max(-2 ** 31, min(2 ** 31 - 1, int(x)))


def _java_parse_int(s) -> int | None:
    import re
    if not isinstance(s, str) or not re.fullmatch(r"[+-]?[0-9]+", s):
        return None
    v = int(s)
    return v if -2 ** 31 <= v < 2 ** 31 else None


def _java_parse_double(s: str) -> float | None:
    import re
    t = s.strip()
    if re.fullmatch(r"[+-]?(NaN|Infinity)", t):
        return float(t.replace("Infinity", "inf"))
    if re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?[fFdD]?", t):
        return float(t.rstrip("fFdD"))
    return None


def android_video_policy_map(raw: str | None) -> dict:
    """v97.b.a(configMap["function.video.transcoding.policy"]): split on "," (Kotlin split, empty
    parts kept); fewer than 2 parts → empty map. Each part split on "=": with 2+ pieces, trimmed key
    and value (the second piece), both non-blank → put. Then bitrate (Mbps) → String.valueOf((int)
    (parseDouble × 1e6)) (0 on a parse error), profile base / main / high → 1 / 2 / 8, else 0."""
    out: dict = {}
    if not raw or not raw.strip():
        return out
    parts = raw.split(",")
    if len(parts) <= 1:
        return out
    for part in parts:
        kv = part.split("=")
        if len(kv) > 1:
            k, v = kv[0].strip(), kv[1].strip()
            if k and v:
                out[k] = v
    if out.get("bitrate"):
        d = _java_parse_double(out["bitrate"])
        out["bitrate"] = str(_java_int(d * 1000000.0) if d is not None else 0)
    if out.get("profile"):
        out["profile"] = str({"base": 1, "main": 2, "high": 8}.get(out["profile"].lower(), 0))
    return out


def android_video_policy(raw: str | None) -> dict:
    """l97.a.C4169a.a(v97.b.a(raw)): a value is used when it parses as an int > 0, else the default.
    width / height default 960 / 540 (both reset when width < 640 or height < 480), bitrate 1200000,
    fps 30, profile 1 (level 512; 2 → 4096, 8 → 2048), ifameinterval 1."""
    m = android_video_policy_map(raw)

    def c(key, default):
        v = _java_parse_int(m.get(key))
        return v if v is not None and v > 0 else default
    w, h = c("width", 960), c("height", 540)
    if w < 640 or h < 480:
        w, h = 960, 540
    profile = c("profile", 1)
    level = {2: 4096, 8: 2048}.get(profile, 512)
    return {"width": w, "height": h, "bitrate": c("bitrate", 1200000), "fps": c("fps", 30),
            "profile": profile, "level": level, "iframe_interval": c("ifameinterval", 1)}


def android_video_target_size(w: int, h: int, rotation: int, pw: int = 960, ph: int = 540) -> tuple[int, int]:
    """f87.l.g() output width / height (float32): caps L × S = max / min of the policy size, portrait
    sources (w / h < 1 while L / S > 1) get ph wide × pw high; a source within the caps keeps its
    size, else it is scaled down by its ratio ((int)(x + 0.5)); odd values + 1; rotation 90 / 270 →
    width and height swapped (the output is written with rotation 0)."""
    r0, r2 = _f32(w), _f32(h)
    big, small = (_f32(ph), _f32(pw)) if ph > pw else (_f32(pw), _f32(ph))
    ratio, cap_ratio = _f32(r0 / r2), _f32(big / small)
    if (ratio > 1 and cap_ratio < 1) or (ratio < 1 and cap_ratio > 1):
        cap_w, cap_h = _f32(ph), _f32(pw)
        cap_ratio = _f32(cap_w / cap_h)
    else:
        cap_w, cap_h = big, small
    if r0 > cap_w or r2 > cap_h:
        if ratio > cap_ratio:
            ow, oh = int(_f32(cap_w + 0.5)), int(_f32(_f32(cap_w / ratio) + 0.5))
        else:
            ow, oh = int(_f32(_f32(ratio * cap_h) + 0.5)), int(_f32(cap_h + 0.5))
    else:
        ow, oh = int(r0), int(r2)
    ow += ow % 2
    oh += oh % 2
    if rotation % 360 in (90, 270):
        ow, oh = oh, ow
    return ow, oh


def _bundled_tool(name: str) -> str | None:
    """ffmpeg / ffprobe bundled next to a frozen executable (bin/<name>)."""
    import sys
    if not getattr(sys, "frozen", False):
        return None
    ext = ".exe" if sys.platform == "win32" else ""
    p = os.path.join(os.path.dirname(os.path.realpath(sys.executable)), "bin", name + ext)
    return p if os.path.isfile(p) and os.access(p, os.X_OK) else None


def android_video_tools() -> tuple[str, str]:
    """ffmpeg / ffprobe (bundled bin/, then PATH, then platform default dirs); MediaUnsupported when missing."""
    import shutil
    import sys
    override = os.environ.get("LINE_FFMPEG_DIR", "").strip()
    ext = ".exe" if sys.platform == "win32" else ""
    hint = "winget install Gyan.FFmpeg" if sys.platform == "win32" else "brew install ffmpeg"
    extra_dirs = (
        (os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "ffmpeg", "bin"),)
        if sys.platform == "win32" else ANDROID_VIDEO_TOOL_DIRS
    )
    found = []
    for name in ("ffmpeg", "ffprobe"):
        if override.lower() == "none":
            p = None
        elif override:
            cand = os.path.join(override, name + ext)
            p = cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None
        else:
            p = _bundled_tool(name) or shutil.which(name) or next(
                (os.path.join(d, name + ext) for d in extra_dirs if os.access(os.path.join(d, name + ext), os.X_OK)),
                None,
            )
        if not p:
            raise MediaUnsupported("sending a video as LINE for Android needs ffmpeg and ffprobe (the app always "
                                   "re-encodes the video before uploading it; ffmpeg stands in for its "
                                   f"MediaCodec transcoder): install them (e.g. {hint}) or send "
                                   "the video as a file (as_file=True)")
        found.append(p)
    return found[0], found[1]


def _ff_float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _ff_rate(v) -> float | None:
    if isinstance(v, str) and "/" in v:
        a, b = v.split("/", 1)
        a, b = _ff_float(a), _ff_float(b)
        return a / b if a and b else None
    return _ff_float(v)


def android_video_probe_info(probe: dict, size: int) -> dict:
    """The MediaMetadataRetriever / MediaExtractor values the app reads, from ffprobe JSON:
    width / height / rotation of the first video track (jk8.p1.g(): ≤ 0 → no video), duration ms =
    (longest track µs + 500) / 1000, bitrate = size × 8e6 / longest track µs (MPEG4Extractor),
    frame-rate = round(frames × 1e6 / track µs), audio bitrate / sample rate / channels."""
    streams = probe.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None or int(video.get("width") or 0) <= 0 or int(video.get("height") or 0) <= 0:
        return {}
    rotation = 0
    for sd in video.get("side_data_list") or []:
        if "rotation" in sd:
            rotation = int(round(float(sd["rotation"])))
    if not rotation and (video.get("tags") or {}).get("rotate"):
        rotation = int((video.get("tags") or {})["rotate"])
    if any("rotation" in sd for sd in video.get("side_data_list") or []):
        rotation = -rotation                     # display matrix: counter-clockwise → clockwise degrees
    rotation %= 360
    durs = [d for d in (_ff_float(s.get("duration")) for s in streams if s.get("codec_type") in ("video", "audio"))
            if d]
    dur_us = int(max(durs) * 1e6) if durs else int((_ff_float((probe.get("format") or {}).get("duration")) or 0) * 1e6)
    vdur = _ff_float(video.get("duration"))
    frames = int(video.get("nb_frames") or 0)
    fps = (frames * 1000000 + int(vdur * 1e6) // 2) // int(vdur * 1e6) if frames and vdur else None
    if not fps:
        r = _ff_rate(video.get("avg_frame_rate")) or _ff_rate(video.get("r_frame_rate"))
        fps = int(round(r)) if r else None
    info = {"width": int(video["width"]), "height": int(video["height"]), "rotation": rotation,
            "duration_ms": (dur_us + 500) // 1000 if dur_us > 0 else None,
            "bitrate": size * 8000000 // dur_us if dur_us > 0 else None, "fps": fps, "audio": None}
    if audio is not None:
        info["audio"] = {"bitrate": int(audio["bit_rate"]) if str(audio.get("bit_rate") or "").isdigit() else None,
                         "sample_rate": int(audio.get("sample_rate") or 0) or None,
                         "channels": int(audio.get("channels") or 0) or None}
    return info


def android_video_ffmpeg_args(src: str, dst: str, info: dict, policy: dict, ffmpeg: str = "ffmpeg") -> list[str]:
    """ffmpeg arguments for f87.l.g()'s targets: H.264 (baseline, level 3.1) at the
    android_video_target_size() size, bitrate min(source, policy), fps min(source, policy) by
    dropping frames, a key frame every ifameinterval s; AAC bitrate min(source or 96000, 96000),
    sample rate min(source, 48000), channels min(source, 2), no audio track when the source has
    none; autorotated frames (rotation 0), no metadata, no +faststart (qt_faststart runs after)."""
    ow, oh = android_video_target_size(info["width"], info["height"], info.get("rotation") or 0,
                                       policy["width"], policy["height"])
    vbit = min(info["bitrate"], policy["bitrate"]) if info.get("bitrate") else policy["bitrate"]
    fps = policy["fps"]
    vf = f"scale={ow}:{oh}"
    if info.get("fps") and info["fps"] > fps:
        vf += f",fps={fps}"
    gop = max(1, int(round(min(info.get("fps") or fps, fps) * policy["iframe_interval"])))
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src,
            "-map", "0:v:0", "-vf", vf, "-fps_mode", "passthrough",
            "-c:v", "libx264", "-profile:v", "baseline", "-level:v", "3.1", "-pix_fmt", "yuv420p",
            "-b:v", str(vbit), "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-force_key_frames", f"expr:gte(t,n_forced*{policy['iframe_interval']})"]
    a = info.get("audio")
    if a:
        amax, rmax, cmax = ANDROID_VIDEO_AUDIO_MAX
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", str(min(a.get("bitrate") or amax, amax))]
        if a.get("sample_rate"):
            args += ["-ar", str(min(a["sample_rate"], rmax))]
        if a.get("channels"):
            args += ["-ac", str(min(a["channels"], cmax))]
    else:
        args += ["-an"]
    args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-threads", "2", "-f", "mp4", dst]
    return args


def android_v1_video_params(name: str, chat_mid: str, local_id: int, duration_ms: int | None,
                            size: int) -> list[tuple[str, str | None]]:
    """h51.z: new f54.e(null → "1.0", null, null, "<UUID>.mp4", VIDEO, null, tomid, reqseq, duration,
    null, 6375) through w44.a.a() (VIDEO puts duration, as AUDIO) and n44.i.b() (range)."""
    return [
        ("ver", "1.0"), ("ver", "1.0"), ("userid", None), ("name", name), ("lang", None), ("cat", None),
        ("type", "VIDEO"), ("tomid", chat_mid),
        ("duration", str(int(duration_ms)) if duration_ms is not None else None), ("oid", "reqseq"),
        ("reqseq", str(int(local_id))), ("range", f"bytes 0-{size - 1}/{size}"),
    ]


def _run_tool(args: list[str], timeout: float = 900.0) -> bytes:
    import subprocess
    p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"{os.path.basename(args[0])} failed ({p.returncode}): "
                           f"{p.stderr.decode('utf-8', 'replace').strip()[-400:]}")
    return p.stdout


def android_probe_video(data: bytes, tools: tuple[str, str] | None = None) -> dict:
    """ffprobe the original → android_video_probe_info(); MediaUnsupported when it has no video."""
    import tempfile
    _, ffprobe = tools or android_video_tools()
    with tempfile.TemporaryDirectory(prefix="line-video-") as d:
        src = os.path.join(d, "source")
        with open(src, "wb") as f:
            f.write(data)
        try:
            probe = json.loads(_run_tool([ffprobe, "-v", "error", "-print_format", "json", "-show_format",
                                          "-show_streams", src], 120.0))
        except RuntimeError as e:
            raise MediaUnsupported(f"the file could not be read as a video ({e})") from None
    info = android_video_probe_info(probe, len(data))
    if not info:
        raise MediaUnsupported("no video track with a size (jk8.p1.g(): width / height ≤ 0): not a video")
    return info


def android_transcode_video(data: bytes, info: dict, policy: dict, tools: tuple[str, str] | None = None) -> dict:
    """Transcode the original (android_video_ffmpeg_args), then qt_faststart (lr8.a; the transcoded
    file unchanged when that fails). Returns {args, data}."""
    import tempfile
    ffmpeg, _ = tools or android_video_tools()
    with tempfile.TemporaryDirectory(prefix="line-video-") as d:
        src, dst = os.path.join(d, "source"), os.path.join(d, "out.mp4")
        with open(src, "wb") as f:
            f.write(data)
        args = android_video_ffmpeg_args(src, dst, info, policy, ffmpeg)
        _run_tool(args)
        with open(dst, "rb") as f:
            out = f.read()
    return {"args": args, "data": qt_faststart(out) or out}


ANDROID_DENSITY_ENV = "LINE_ANDROID_DENSITY_DPI"
ANDROID_VIDEO_THUMB_DP = 240                   # 0x7f070216 chat_ui_row_message_image_max_width (default config only)
ANDROID_VIDEO_THUMB_QUALITY = 80               # s41.g.g(): s(80, bitmap, <localId>.thumb)


def android_density_dpi() -> int | None:
    """LINE_ANDROID_DENSITY_DPI (DisplayMetrics.densityDpi of the presented device), or None when unset
    or not a positive integer. The client sends no density to LINE; the APK cannot decide it."""
    raw = (os.environ.get(ANDROID_DENSITY_ENV) or "").strip()
    try:
        v = int(raw)
    except ValueError:
        return None
    return v if v > 0 else None


def android_dimension_px(dp: float, dpi: int) -> int:
    """Resources.getDimensionPixelSize(): (int)(dp × densityDpi/160 + 0.5), at least 1 for dp > 0."""
    px = int(dp * (dpi / 160.0) + 0.5)
    return px if px != 0 else (1 if dp > 0 else 0)


def android_fit_within(w: int, h: int, bw: int, bh: int) -> tuple[int, int]:
    """Scale (w, h) down to fit inside bw × bh keeping the aspect ratio; never up."""
    if w <= bw and h <= bh:
        return w, h
    s = min(bw / w, bh / h)
    return max(int(round(w * s)), 1), max(int(round(h * s)), 1)


def android_video_frame(data: bytes, duration_ms: int | None, tools: tuple[str, str] | None = None) -> bytes:
    """The frame ThumbnailUtils.createVideoThumbnail() starts from: the embedded cover picture when the
    file has one, otherwise the sync frame nearest duration/2 (OPTION_CLOSEST_SYNC; ffmpeg seeks to the
    keyframe without accurate seek). Returns PNG bytes. Taken from the ORIGINAL file (s41.g q41.d.c(uri))."""
    import tempfile
    ffmpeg, ffprobe = tools or android_video_tools()
    with tempfile.TemporaryDirectory(prefix="line-video-") as d:
        src, dst = os.path.join(d, "source"), os.path.join(d, "frame.png")
        with open(src, "wb") as f:
            f.write(data)
        try:
            probe = json.loads(_run_tool([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", src],
                                         120.0))
        except RuntimeError:
            probe = {}
        cover = next((s for s in probe.get("streams") or []
                      if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")), None)
        if cover is not None:
            args = [ffmpeg, "-v", "error", "-y", "-i", src, "-map", f"0:{int(cover['index'])}", "-frames:v", "1", dst]
        else:
            t = max((duration_ms or 0) / 2000.0, 0.0)
            args = [ffmpeg, "-v", "error", "-y", "-noaccurate_seek", "-ss", f"{t:.3f}", "-i", src,
                    "-map", "0:v:0", "-frames:v", "1", dst]
        _run_tool(args, 120.0)
        with open(dst, "rb") as f:
            return f.read()


def android_video_thumbnail(frame: bytes, px: int) -> bytes:
    """s41.g.g(c, q41.d.c(uri), null): createVideoThumbnail(file, Size(px, px)) (the frame scaled to fit
    px × px), drawn on a white ARGB_8888 canvas (drawColor(-1)), rotation 0, JPEG quality 80 →
    "<localId>.thumb", which h51.m.b() uploads unchanged as <OID>__ud-preview."""
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(frame))
    im.load()
    tw, th = android_fit_within(im.size[0], im.size[1], px, px)
    if (tw, th) != im.size:
        im = im.resize((tw, th), Image.Resampling.BILINEAR)
    im = im.convert("RGBA")
    out = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im).convert("RGB")
    return _jpeg(out, ANDROID_VIDEO_THUMB_QUALITY)


def android_chunk_hashes(enc: bytes) -> bytes:
    """a54.c over the cipher output (a54.g.read: iVar.b.update() → c.b()): SHA-256 of each 128 KiB
    ciphertext chunk, concatenated (the HMAC tag excluded) — the body of <OID>__ud-hash."""
    ct = enc[:-32]
    return b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK))


# ── MP4 / M4A (voice messages): Android MediaPlayer duration, lr8.a qt-faststart ──

def _mp4_boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", data, pos)
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def mp4_audio_info(data: bytes) -> dict | None:
    """A plain (not fragmented) MP4 / M4A with only sound tracks: {"duration_ms"} as Android 14's
    MediaPlayer.getDuration() gives it — MPEG4Extractor: file duration mvhd duration * 1e6 /
    timescale (integer), each track mdhd duration * 1e6 / timescale (long double, truncated; 0 or
    all-ones = unset); GenericSource: the largest; NuPlayerDriver: (us + 500) / 1000. None when the
    data is not such a file."""
    top = {t: (a, b) for t, a, b in _mp4_boxes(data)}
    if b"ftyp" not in top or b"moov" not in top or b"moof" in top:
        return None
    ms, me = top[b"moov"]
    durations, kinds = [], []
    for t, a, b in _mp4_boxes(data, ms, me):
        if t == b"mvex":
            return None
        if t == b"mvhd" and b - a >= 20:
            v = data[a]
            if v == 1 and b - a >= 32:
                ts, d = struct.unpack_from(">IQ", data, a + 20)
                d = 0 if d == 0xFFFFFFFFFFFFFFFF else d
            else:
                ts, d = struct.unpack_from(">II", data, a + 12)
                d = 0 if d == 0xFFFFFFFF else d
            if d and ts and d < (2 ** 64 - 1) // 1000000:
                durations.append(d * 1000000 // ts)
        if t == b"trak":
            handler, tdur = None, None
            for t2, a2, b2 in _mp4_boxes(data, a, b):
                if t2 != b"mdia":
                    continue
                for t3, a3, b3 in _mp4_boxes(data, a2, b2):
                    if t3 == b"hdlr" and b3 - a3 >= 12:
                        handler = data[a3 + 8:a3 + 12]
                    if t3 == b"mdhd" and b3 - a3 >= 20:
                        v = data[a3]
                        if v == 1 and b3 - a3 >= 32:
                            ts, d = struct.unpack_from(">IQ", data, a3 + 20)
                            d = 0 if d == 0xFFFFFFFFFFFFFFFF else d
                        else:
                            ts, d = struct.unpack_from(">II", data, a3 + 12)
                            d = 0 if d == 0xFFFFFFFF else d
                        if not ts:
                            return None                      # MPEG4Extractor: ERROR_MALFORMED
                        if d:
                            tdur = d * 1000000 // ts
            kinds.append(handler)
            if tdur is not None:
                durations.append(tdur)
    if not kinds or any(k != b"soun" for k in kinds) or not durations:
        return None
    us = max(durations)
    return {"duration_ms": (us + 500) // 1000}


def _mp4_has_video(data: bytes) -> bool:
    top = {t: (a, b) for t, a, b in _mp4_boxes(data)}
    if b"moov" not in top:
        return False
    for t, a, b in _mp4_boxes(data, *top[b"moov"]):
        if t == b"trak":
            for t2, a2, b2 in _mp4_boxes(data, a, b):
                if t2 == b"mdia":
                    for t3, a3, b3 in _mp4_boxes(data, a2, b2):
                        if t3 == b"hdlr" and data[a3 + 8:a3 + 12] == b"vide":
                            return True
    return False


_QT_KNOWN = {b"free", b"junk", b"mdat", b"moov", b"pnot", b"skip", b"wide", b"PICT", b"ftyp", b"uuid"}


def qt_faststart(data: bytes) -> bytes | None:
    """lr8.a.b() (a qt-faststart port): top-level atoms are walked (ftyp kept, unknown atom → stop);
    only when the last atom read is moov, moov (read from the end of the file) is moved after ftyp
    and every stco / co64 entry (found by scanning moov byte by byte) is raised by the moov size.
    None = the app's false / exception (hu6.y then copies the file unchanged)."""
    n, pos, ftyp, start = len(data), 0, None, 0
    atom_type, atom_size = None, 0
    while pos + 8 <= n:
        atom_size, atom_type = struct.unpack_from(">I4s", data, pos)
        if atom_type == b"ftyp":
            if atom_size > 0x7FFFFFFF or atom_size < 8:
                return None
            if pos + atom_size > n:
                break
            ftyp = data[pos:pos + atom_size]
            pos += atom_size
            start = pos
        else:
            if atom_size == 1:
                if pos + 16 > n:
                    break
                atom_size = struct.unpack_from(">Q", data, pos + 8)[0]
                if atom_size >= 2 ** 63:
                    return None
            pos += atom_size
        if atom_type not in _QT_KNOWN or atom_size < 8:
            break
    if atom_type != b"moov":
        return None
    if atom_size > 0x7FFFFFFF:
        return None
    msize = atom_size
    last = n - msize
    if last < 0:
        return None
    moov = bytearray(data[last:last + msize])
    if len(moov) < 16 or moov[12:16] == b"cmov":
        return None
    i = 0
    while len(moov) - i >= 8:
        t = bytes(moov[i + 4:i + 8])
        if t in (b"stco", b"co64"):
            if struct.unpack_from(">I", moov, i)[0] > len(moov) - i:
                return None
            i += 12
            if len(moov) - i < 4:
                return None
            count = struct.unpack_from(">i", moov, i)[0]
            i += 4
            if count < 0:
                return None
            if t == b"stco":
                if len(moov) - i < count * 4:
                    return None
                for _ in range(count):
                    v = struct.unpack_from(">I", moov, i)[0] + msize
                    if v >= 2 ** 32:
                        return None
                    struct.pack_into(">I", moov, i, v)
                    i += 4
            else:
                if len(moov) - i < count * 8:
                    return None
                for _ in range(count):
                    v = (struct.unpack_from(">Q", moov, i)[0] + msize) & 0xFFFFFFFFFFFFFFFF
                    struct.pack_into(">Q", moov, i, v)
                    i += 8
        else:
            i += 1
    return (ftyp or b"") + bytes(moov) + data[start:last]


def java_split(s: str, sep: str) -> list[str]:
    """String.split(Pattern.quote(sep)) with limit 0: trailing empty strings removed."""
    parts = s.split(sep)
    while parts and parts[-1] == "":
        parts.pop()
    return parts


def android_content_type(name: str, obs_type: str) -> str:
    """r44.g.a(): MimeTypeMap.getMimeTypeFromExtension(last part of name.split("\\.")) (Android 14
    table, src/android/mimemap.py; an exception — e.g. a name of dots only — leaves it null); when
    that is empty the type decides: IMAGE image/jpeg, VIDEO video/mp4, AUDIO audio/mp3, else "".
    The whole name is looked up when it has no ".": "<localId>" is null for every id except 323
    (text/h323 in the table), which the app sends like that too."""
    mime = None
    if name:
        parts = java_split(name, ".")
        if parts:
            from ..android.mimemap import mime_type_from_extension
            mime = mime_type_from_extension(parts[-1])
    if mime:
        return mime
    return {"IMAGE": "image/jpeg", "VIDEO": "video/mp4", "AUDIO": "audio/mp3"}.get(obs_type, "")


# ── Android flow V2 (E2EE OBS) image upload: request pieces ──

ANDROID_V2_SID = {1: "emi", 2: "emv", 3: "ema", 14: "emf"}      # h51.a0.d() / h51.m.b()
ANDROID_THUMBNAIL_PIXELS = 250000                               # s41.g.o(THUMBNAIL_IMAGE)
ANDROID_THUMBNAIL_QUALITY = 80                                  # s41.g.g(): compress(JPEG, 80)
# h51.d / x41.a: flowMap values (jm8.ld) and the content type keys (jm8.p7)
FLOW_V1, FLOW_V2 = 1, 2
CT_IMAGE, CT_VIDEO, CT_AUDIO, CT_FILE = 1, 2, 3, 14


def android_v2_params(name: str, size: int) -> list[tuple[str, str | None]]:
    """The puts of r44.g() + w44.a.a(h51.m.a(name)) + n44.i.b() rVar.g.c(0, size), in order.
    h51.m.a(): new f54.e("2.0", null, null, name, FILE, …, 8166) → userid / oid / cat / tomid /
    quality / reqseq / duration / attr null; w44.a.a() puts ver, userid, name, lang, cat, type,
    tomid and (reqseq empty) oid = null; n44.i.b() always adds range for the upload length
    (encrypted size = file + 32). org.json drops the null values: ver, name, type, range remain.
    (AUDIT_MEDIA_V2 §2.3 listed only three keys; n44.i.b() line `rVar.g.c(j, rVar.f)` runs for
    every upload, so range is there too.)"""
    return [
        ("ver", "1.0"),                                # r44.g()
        ("ver", "2.0"),
        ("userid", None),
        ("name", name),
        ("lang", None),
        ("cat", None),
        ("type", "FILE"),                              # e54.b.FILE.toString() = enum name
        ("tomid", None),
        ("oid", None),                                 # w44.a.a(): reqseq empty → put("oid", eVar.c)
        ("range", f"bytes 0-{size - 1}/{size}"),
    ]


def android_v2_upload_path(sid: str, object_name: str) -> str:
    """h51.a0.d(type, str): /r/talk/{emi|emv|ema|emf}/{str} (OkHttp addPathSegment)."""
    return f"/r/talk/{sid}/{object_name}"


def android_v2_reqid() -> str:
    """h51.i.a(): "reqid-" + UUID.randomUUID() (lower case, with hyphens)."""
    import uuid
    return f"reqid-{uuid.uuid4()}"


# ── Android files (j1.f → pk8.e / pk8.f) ──

ANDROID_FILE_MAX_BYTES = 1073741824                # pk8.e / pk8.f: "The file is larger than 1GB." (413)


def android_file_extension(name: str) -> str:
    """jk8.p1: bq8.d0.r0('.', name, "") (substringAfterLast) lower-cased with Locale.ENGLISH."""
    return name.rsplit(".", 1)[1].lower() if "." in name else ""


def android_file_whitelist_allows(name: str, whitelist: str, square: bool = False) -> bool:
    """nh5.e0.a(!square): whitelist.split(",") as a set (not trimmed, not lower-cased), plus "" for a
    non-Square chat (mm8.z0.g adds it); jk8.p1 tests the lower-cased extension against it."""
    allowed = set((whitelist or "").split(","))
    if not square:
        allowed.add("")
    return android_file_extension(name) in allowed


def android_v1_file_params(name: str, chat_mid: str, local_id: int, size: int) -> list[tuple[str, str | None]]:
    """h51.r.i(): new f54.e(null → "1.0", null, null, fileName, FILE, null, tomid, reqseq, null, null,
    7399) through w44.a.a() and n44.i.b(); content-type android_content_type(name, "FILE")."""
    return [
        ("ver", "1.0"), ("ver", "1.0"), ("userid", None), ("name", name), ("lang", None), ("cat", None),
        ("type", "FILE"), ("tomid", chat_mid), ("oid", "reqseq"), ("reqseq", str(int(local_id))),
        ("range", f"bytes 0-{size - 1}/{size}"),
    ]


def android_thumbnail(data: bytes) -> bytes:
    """s41.g.g(): from the source image, inSampleSize for 250000 × 4 pixels (gf8.r.c), scaled to at
    most 250000 pixels (s41.g.q()), drawn on a white ARGB_8888 canvas (drawColor(-1)), rotated by
    EXIF (Matrix), JPEG quality 80, no EXIF. Saved as "<localId>.thumb"."""
    import math
    from PIL import Image
    im = _open_image(data)
    rotation = _exif_rotation(im)
    w, h = im.size
    s = android_sample_size(w, h, ANDROID_THUMBNAIL_PIXELS * 4)
    if s > 1:
        dw, dh = ((math.ceil(w / s), math.ceil(h / s)) if im.format == "JPEG" else
                  (max(w // s, 1), max(h // s, 1)))
        im = im.resize((dw, dh), Image.Resampling.BOX)
    tw, th = android_scaled_size(im.size[0], im.size[1], ANDROID_THUMBNAIL_PIXELS)
    if (tw, th) != im.size:
        im = im.resize((tw, th), Image.Resampling.BILINEAR)
    im = im.convert("RGBA")
    canvas = Image.new("RGBA", im.size, (255, 255, 255, 255))
    out = Image.alpha_composite(canvas, im).convert("RGB")
    return _jpeg(_rotate(out, rotation), ANDROID_THUMBNAIL_QUALITY)


def android_media_content_info(source: bytes, stored_size: int) -> str:
    """jk8.p1.m() for a still image sent as original: JSONObject (insertion order) with
    category "original", fileSize = the stored original's length, extension from the image type
    (l51.c: jpeg → jpg, png, gif, bmp; anything else jpg), width / height from decodeBounds of the
    source, swapped for EXIF Orientation 6 / 8 (jk8.p1.d()). No "animated" key for still images."""
    im = _open_image(source)
    ext = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "BMP": "bmp"}.get((im.format or "").upper(), "jpg")
    w, h = im.size
    try:
        orientation = im.getexif().get(0x0112)
    except Exception:
        orientation = None
    if orientation in (6, 8):
        w, h = h, w
    return ('{"category":"original","fileSize":%d,"extension":"%s","width":%d,"height":%d}'
            % (int(stored_size), ext, w, h))


# ── Android image preprocessing (s41.g) ──

def _f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _java_round_f(x: float) -> int:
    """Math.round(float): floor(x + 0.5f) in float arithmetic."""
    import math
    return int(math.floor(_f32(_f32(x) + 0.5)))


def android_sample_size(w: int, h: int, max_pixels: int) -> int:
    """gf8.r.c(w, h, maxPixels): 2^max(0, ceil(log4(w*h / maxPixels)))."""
    import math
    if w <= 0 or h <= 0:
        return 0
    return int(math.pow(2.0, int(max(0.0, math.ceil(math.log(w * h / max_pixels) / math.log(4.0))))))


def android_scaled_size(width: int, height: int, budget: int) -> tuple[int, int]:
    """s41.g.q(): target size of a decoded bitmap for a pixel budget."""
    import math
    area = width * height
    sw = width if area <= budget else int(math.sqrt(budget / area) * width)
    sh = height if area <= budget else int(math.sqrt(budget / area) * height)
    sw, sh = min(sw, ANDROID_MAX_SIDE), min(sh, ANDROID_MAX_SIDE)
    if sw == 0 or sh == 0:
        return max(sw, 1), max(sh, 1)
    if sw == width and sh == height:
        return sw, sh
    f2 = _f32(_f32(width) / _f32(height))
    f3, f4 = _f32(sw), _f32(sh)
    if f2 <= _f32(f3 / f4):
        return max(_java_round_f(_f32(f4 * f2)), 1), sh
    return sw, max(_java_round_f(_f32(f3 / f2)), 1)


def _exif_rotation(im) -> int:
    """s41.g.c(): Orientation 3 → 180, 6 → 90, 8 → 270, anything else 0 (clockwise degrees)."""
    try:
        o = im.getexif().get(0x0112)
    except Exception:
        return 0
    return {3: 180, 6: 90, 8: 270}.get(o, 0)


def _rotate(im, degrees: int):
    from PIL import Image
    t = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    return im.transpose(t[degrees]) if degrees in t else im


def _to_rgb(im):
    """A Bitmap compressed as JPEG has no alpha: transparent pixels end up black (ARGB → RGB)."""
    from PIL import Image
    if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (0, 0, 0, 255))
        return Image.alpha_composite(bg, im).convert("RGB")
    return im.convert("RGB")


def _jpeg(im, quality: int) -> bytes:
    import io
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=int(quality))     # no exif= → no EXIF segment
    return buf.getvalue()


def _open_image(data: bytes):
    import io
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:
        raise ValueError(f"not an image this client can decode ({e})") from None
    if getattr(im, "is_animated", False):
        raise MediaUnsupported("animated images are not sent: how the app sends them was not traced")
    return im


def android_standard_image(data: bytes, max_dim: int = ANDROID_IMAGE_MEDIUM[0],
                           quality: int = ANDROID_IMAGE_MEDIUM[1]) -> bytes:
    """s41.g.t(): decode with inSampleSize (JPEG: libjpeg scaling, ceil), scale to the budget
    (bilinear, createScaledBitmap(filter = true)), rotate by EXIF, JPEG at `quality`."""
    import math
    from PIL import Image
    im = _open_image(data)
    rotation = _exif_rotation(im)
    budget = max_dim * max_dim                       # s41.g.o(STANDARD_IMAGE)
    w, h = im.size
    s = android_sample_size(w, h, budget * 4)
    if s > 1:
        dw, dh = ((math.ceil(w / s), math.ceil(h / s)) if im.format == "JPEG" else
                  (max(w // s, 1), max(h // s, 1)))
        im = im.resize((dw, dh), Image.Resampling.BOX)
    tw, th = android_scaled_size(im.size[0], im.size[1], budget)
    if (tw, th) != im.size:
        im = im.resize((tw, th), Image.Resampling.BILINEAR)
    return _jpeg(_rotate(_to_rgb(im), rotation), quality)


def _tiff_strip(tiff: bytearray) -> bytearray:
    """Remove the nf8.a.b tags from a TIFF/EXIF block in place: each removed entry is taken out
    of its IFD (later entries move up, the count drops, the freed slot is zeroed), its value
    bytes are zeroed, an emptied GPS IFD loses its pointer. Offsets of everything kept stay
    valid because nothing is moved outside the IFD tables."""
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return tiff
    e = "<" if tiff[:2] == b"II" else ">"
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}

    def u16(o):
        return struct.unpack_from(e + "H", tiff, o)[0]

    def u32(o):
        return struct.unpack_from(e + "I", tiff, o)[0]

    def entries(ifd):
        if ifd <= 0 or ifd + 2 > len(tiff):
            return []
        n = u16(ifd)
        if ifd + 2 + n * 12 + 4 > len(tiff):
            return []
        return [(ifd + 2 + i * 12, u16(ifd + 2 + i * 12)) for i in range(n)]

    def strip(ifd, remove):
        ents = entries(ifd)
        if not ents:
            return 0
        n = len(ents)
        keep = []
        for off, tag in ents:
            if tag in remove:
                typ, cnt = u16(off + 2), u32(off + 4)
                size = sizes.get(typ, 1) * cnt
                if size > 4:
                    vo = u32(off + 8)
                    if vo + size <= len(tiff):
                        tiff[vo:vo + size] = bytes(size)
            else:
                keep.append(bytes(tiff[off:off + 12]))
        if len(keep) == n:
            return n
        nxt = bytes(tiff[ifd + 2 + n * 12: ifd + 6 + n * 12])
        table = struct.pack(e + "H", len(keep)) + b"".join(keep) + nxt
        tiff[ifd: ifd + 6 + n * 12] = table + bytes(6 + n * 12 - len(table))
        return len(keep)

    ifd0 = u32(4)
    ptrs = {tag: u32(off + 8) for off, tag in entries(ifd0) if tag in (_EXIF_IFD_POINTER, _GPS_IFD_POINTER)}
    if _EXIF_IFD_POINTER in ptrs:
        strip(ptrs[_EXIF_IFD_POINTER], _EXIF_SUB_TAGS)
    gps_left = strip(ptrs[_GPS_IFD_POINTER], _GPS_TAGS) if _GPS_IFD_POINTER in ptrs else 0
    remove0 = set(_EXIF_DATE_TAGS)
    if _GPS_IFD_POINTER in ptrs and gps_left == 0:
        remove0.add(_GPS_IFD_POINTER)
        g = ptrs[_GPS_IFD_POINTER]
        if 0 < g and g + 6 <= len(tiff):
            tiff[g:g + 6] = bytes(6)                     # the emptied GPS IFD (count + next)
    ents0 = entries(ifd0)
    n0 = len(ents0)
    ifd1 = u32(ifd0 + 2 + n0 * 12) if ents0 else 0
    strip(ifd0, remove0)
    if ifd1:
        strip(ifd1, set(_EXIF_DATE_TAGS))
    return tiff


def strip_private_exif(data: bytes) -> bytes:
    """nf8.a.a(file): clear the 38 tags of EXIF_PRIVATE_TAGS in a JPEG (APP1 "Exif") or PNG (eXIf)
    file; GIF / BMP are left as they are (ExifInterface cannot save them, the app ignores that
    error). The pixel data is not touched."""
    import zlib
    buf = bytearray(data)
    if buf[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(buf) and buf[i] == 0xFF:
            marker = buf[i + 1]
            if marker in (0xD9, 0xDA):
                break
            seg = struct.unpack_from(">H", buf, i + 2)[0]
            if marker == 0xE1 and buf[i + 4:i + 10] == b"Exif\x00\x00":
                start, end = i + 10, i + 2 + seg
                buf[start:end] = _tiff_strip(bytearray(buf[start:end]))
            i += 2 + seg
        return bytes(buf)
    if buf[:8] == b"\x89PNG\r\n\x1a\n":
        i = 8
        while i + 12 <= len(buf):
            length = struct.unpack_from(">I", buf, i)[0]
            ctype = bytes(buf[i + 4:i + 8])
            if ctype == b"eXIf":
                body = _tiff_strip(bytearray(buf[i + 8:i + 8 + length]))
                buf[i + 8:i + 8 + length] = body
                struct.pack_into(">I", buf, i + 8 + length, zlib.crc32(ctype + bytes(body)) & 0xFFFFFFFF)
            if ctype == b"IEND":
                break
            i += 12 + length
        return bytes(buf)
    return data


def android_original_image(data: bytes, quality: int = ANDROID_IMAGE_MEDIUM[1]) -> bytes:
    """s41.g.e() IMAGE_ORIGINAL: jpeg / png / gif / bmp (l51.c) copied and their private EXIF
    tags cleared (nf8.a.a); anything else decoded, rotated by EXIF and re-encoded as JPEG at the
    image setting's quality, unscaled."""
    im = _open_image(data)
    if (im.format or "").upper() in ("JPEG", "PNG", "GIF", "BMP"):
        return strip_private_exif(data)
    return _jpeg(_rotate(_to_rgb(im), _exif_rotation(im)), quality)


class NativeMedia:
    CACHE_BYTES = 64 * 1024 * 1024

    def __init__(self, client: "NativeClient", http: httpx.Client | None = None):
        self.c = client
        self.platform = _platform(client)
        self.http = http or _new_http()
        self._token: str | None = None
        self._token_expires: float | None = None
        # Mac: featureType → (token, expiry epoch seconds or None); acquire failures / last failure
        self._mac_tokens: dict[int, tuple[str, float | None]] = {}
        self._mac_failures = 0
        self._mac_failed_at = 0.0
        # Mac: chat → (mediaMessageFlowExpiredAt ms, flowMap {str(type): flow})
        self._mac_flows: dict[str, tuple[int, dict]] = {}
        self._cache: "collections.OrderedDict" = collections.OrderedDict()

    # auth

    def _obs_token(self, feature_type: int = 2) -> str:
        if self.platform != "android":
            return self._mac_obs_token(feature_type)
        if self._token and (self._token_expires is None or time.time() < self._token_expires):
            return self._token
        ttl, token = parse_obs_token(self.c.acquire_encrypted_access_token(2))
        self._token = token
        self._token_expires = (time.time() + android_token_lifetime(ttl) if ttl else None)
        return token

    def _mac_obs_token(self, feature_type: int = 2) -> str:
        hit = self._mac_tokens.get(feature_type)
        if hit and (hit[1] is None or time.time() <= hit[1]):
            return hit[0]
        self._mac_tokens.pop(feature_type, None)
        if self._mac_failures:
            wait = min(MAC_TOKEN_RETRY_MAX_S, self._mac_failures) - (time.monotonic() - self._mac_failed_at)
            if wait > 0:
                raise RuntimeError(f"OBS token request failed earlier; not asked again for {wait:.1f} s")
        try:
            number, token = parse_obs_token(self.c.acquire_encrypted_access_token(feature_type))
        except Exception:
            self._mac_failures += 1
            self._mac_failed_at = time.monotonic()
            raise
        self._mac_failures = 0
        expiry = float(number) if number and MAC_EPOCH_MIN <= number <= MAC_EPOCH_MAX else None
        self._mac_tokens[feature_type] = (token, expiry)
        return token

    def _drop_token(self) -> None:
        self._token, self._token_expires = None, None
        self._mac_tokens.clear()

    def _identity(self) -> dict:
        device = getattr(self.c, "device", None)
        if device is not None:
            return device.media_headers()
        return {"user-agent": config.user_agent(), "x-line-application": config.app_name()}

    def _download_headers(self, message_id: str | None, obs: bool = True) -> dict:
        if self.platform == "mac":
            # 0x10200a214: item headers (X-Talk-Meta, E2EE only), Connection, X-Line-Access only
            # for an OBS URL (0x102009210); then the CommLib global table (User-Agent,
            # X-Line-Application, x-lal)
            h = {}
            if message_id is not None:
                h["x-talk-meta"] = talk_meta(message_id, "mac")
            h["connection"] = "Keep-Alive"
            if obs:
                h["x-line-access"] = self._obs_token()
            h.update(self._identity())
            lal = self._mac_lal()
            if lal:
                h["x-lal"] = lal
            # CommLib adds it unless the request path's extension is a zip / image MIME type
            # (0x10120ec10; HttpClient+0x468 is the parsed path): no OBS media path has one
            h["accept-encoding"] = "gzip, deflate"
            return h
        h = {**self._identity(), "x-line-access": self._obs_token()}
        if message_id is not None:
            h["x-talk-meta"] = talk_meta(message_id, self.platform)
        return h

    def _mac_lal(self) -> str | None:
        device = getattr(self.c, "device", None)
        headers = getattr(device, "headers", None)
        if headers is None:
            return None
        try:
            return headers().get("x-lal")
        except Exception:
            return None

    def _get(self, url: str, headers: dict) -> httpx.Response:
        """One GET, no automatic retry. 401 drops the cached OBS token and raises."""
        r = self.http.request("GET", url, headers=headers)
        if r.status_code == 401:
            self._drop_token()
            raise PermissionError("OBS rejected the access token (401); the token was dropped, "
                                  "try again later")
        return r

    # download

    def _download_override(self, url: str) -> dict:
        # p80.y.d(): OBS-host URLs get X-Line-Access / X-Line-Application, others no LINE headers
        if (urlsplit(url).hostname or "").lower() == OBS_HOST:
            headers = {**self._identity(), "x-line-access": self._obs_token()}
        else:
            headers = {"user-agent": self._identity()["user-agent"]}
        r = self._get(url, headers)
        r.raise_for_status()
        return {"data": r.content, "mime": r.headers.get("content-type"), "encrypted": False, "path": url}

    def download(self, message: dict, preview: bool = False, max_bytes: int = 100 * 1024 * 1024) -> dict:
        meta = message.get("contentMetadata") or {}
        ct = message.get("contentType")
        if ct not in MEDIA_CONTENT_TYPES:
            raise ValueError(f"not a media message (contentType {ct})")
        if self.platform == "mac":
            if meta.get("e2eeVersion") and not meta.get("ENC_KM") and (message.get("chunks") or message.get("_e2eeError")):
                raise ValueError("message is still encrypted; decrypt it first")
            return self._download_mac(message, preview, max_bytes)
        override = meta.get("PREVIEW_URL" if preview else "DOWNLOAD_URL")
        if override:
            return self._download_override(override)
        km = meta.get("ENC_KM")
        if meta.get("e2eeVersion") and not km and (message.get("chunks") or message.get("_e2eeError")):
            raise ValueError("message is still encrypted; decrypt it first")
        path = media_path(message, preview, self.platform)
        key = (path, km)
        if key in self._cache:
            self._cache.move_to_end(key)
            return {**self._cache[key], "cached": True}
        r = self._get(OBS_BASE + path, self._download_headers(message["id"] if km else None))
        if r.status_code == 404:
            raise FileNotFoundError("media no longer available on the server (expired or deleted)")
        r.raise_for_status()
        if len(r.content) > max_bytes:
            raise ValueError(f"media too large ({len(r.content)} bytes)")
        data = decrypt_media(r.content, km, is_video=(ct == 2 and not preview)) if km else r.content
        out = {"data": data, "mime": r.headers.get("content-type"), "encrypted": bool(km), "path": path}
        return self._remember(key, out)

    def _remember(self, key, out: dict) -> dict:
        self._cache[key] = out
        while sum(len(v["data"]) for v in self._cache.values()) > self.CACHE_BYTES and len(self._cache) > 1:
            self._cache.popitem(last=False)
        return out

    def _download_mac(self, message: dict, preview: bool, max_bytes: int) -> dict:
        """One GET as the Mac app's FileTransManager download item (module doc, DOWNLOAD)."""
        meta = message.get("contentMetadata") or {}
        ct = message.get("contentType")
        path, sid, encrypted = mac_download_target(message, preview)
        km = (meta.get("ENC_KM") or meta.get("keyMaterial")) if encrypted else None   # 0x101d23628
        if encrypted and not km:
            raise ValueError("encrypted media message without key material (ENC_KM / keyMaterial); "
                             "decrypt the message first")
        # PREVIEW_URL (image preview, media info +0xc8) / DOWNLOAD_URL (0x101d21a04) become the
        # item's URL (+0x88); vt+0x188 builds one only when it is empty (0x10201dd04)
        url = meta.get("PREVIEW_URL" if preview else "DOWNLOAD_URL") or (OBS_BASE + path)
        key = (url, km)
        if key in self._cache:
            self._cache.move_to_end(key)
            return {**self._cache[key], "cached": True}
        r = self._get(url, self._download_headers(message["id"] if encrypted else None,
                                                  obs=(urlsplit(url).hostname or "").lower() == OBS_HOST))
        if r.status_code == 404:
            raise FileNotFoundError("media no longer available on the server (expired or deleted)")
        r.raise_for_status()
        if len(r.content) > max_bytes:
            raise ValueError(f"media too large ({len(r.content)} bytes)")
        # vt+0x320: chunk-hash HMAC only for an "emv" video original; previews use item+0xf8's path
        video = encrypted and sid == "emv" and ct == 2 and not preview
        data = decrypt_media(r.content, km, is_video=video) if encrypted else r.content
        out = {"data": data, "mime": r.headers.get("content-type"), "encrypted": encrypted,
               "path": path if url == OBS_BASE + path else url}
        return self._remember(key, out)

    # Mac media message flow (ChatServiceImpl::checkMediaMessageFlow 0x101d730a4; AUDIT_MAC_MEDIA §4)

    def mac_media_message_flow(self, chat_mid: str, content_type: int) -> int:
        """1 (legacy upload) or 2 (encrypted OBS upload) as the Mac app decides before uploading:
          Square chat (0x101ce785c) or the configMap flag function.media.message.flow.v2.<image|
          video|audio|file> not "Y" (strcasecmp, 0x101d737f0..0x101d739f4; other content types:
          false) → 1, no request. (A debug setting, 0x1003a50f4 vt+0x1c0 > 0, would force its own
          value; it is not modelled.) Otherwise the chat's stored "mediaMessageFlow" (flowMap,
          mediaMessageFlowExpiredAt) when not expired (0x101ce9fc0: expiredAt > 0 and > now ms),
          looked up by to_string(type) (0x101cea0cc: == 2 → 2, else 1); else
          determineMediaMessageFlow({1 chatMid}) and expiredAt = cacheTtlMillis + now
          (0x101f5f5b4..0x101f5f614). A failed request fails the message (MediaFlowFailed).
        The app keeps the cache in its chat database; here it is kept per process, and the local
        clock stands in for the server clock (SessionManager vt+0x178)."""
        if _mac_is_square(chat_mid):
            # checkMediaMessageFlow 0x101d730e8: isSquareChat → 0x101d7314c callback(true, 1), no request
            return 1
        if chat_mid[:1].lower() not in ("u", "c", "r"):
            raise MediaUnsupported("only user / group / room / Square chats (u… / c… / r… / m…) are supported")
        flag = MAC_FLOW_FLAGS.get(content_type)
        if not flag or str(self._mac_config_map().get(flag) or "").lower() != "y":
            return 1
        now_ms = int(time.time() * 1000)
        hit = self._mac_flows.get(chat_mid)
        if not hit or hit[0] <= 0 or hit[0] <= now_ms:
            try:
                res = self.c.determine_media_message_flow(chat_mid)
            except Exception as e:
                raise MediaFlowFailed(f"determineMediaMessageFlow failed ({e}); the app fails the message "
                                      "here (status 5, error 8)") from None
            fmap = (res or {}).get("flowMap") or {}
            hit = (int((res or {}).get("cacheTtlMillis") or 0) + now_ms,
                   {str(k): v for k, v in fmap.items()})
            self._mac_flows[chat_mid] = hit
        return 2 if _as_int(hit[1].get(str(int(content_type)))) == 2 else 1

    def _mac_config_map(self) -> dict:
        """getConfigurations configMap as stored by the client's full sync (no request)."""
        path = getattr(self.c, "cache_path", None)
        if path is None:
            return {}
        try:
            from . import sync_cache
            return (sync_cache.load(path()).get("configurations") or {}).get("configMap") or {}
        except Exception:
            return {}

    # send (Mac: send_mac; Android: images V1 / V2, files V2; everything else off)

    def send(self, to: str, data: bytes, name: str, photo_resolution: str = "original", as_file: bool = False) -> dict:
        if self.platform == "mac":
            return self.send_mac(to, data, name, as_file, photo_resolution)
        if as_file:
            # the app's file picker (j1.f): any file, images included, goes as a FILE message
            return self.send_android_file(to, data, name)
        if not data:
            raise ValueError("file is empty")
        try:
            _open_image(data)
        except ValueError:
            pass
        else:
            return self.send_android_image(to, data, original=(photo_resolution == "original"))
        if mp4_audio_info(data) is not None:
            # an audio file shared to LINE (intent type audio/*, qa8.g / jp5.f VOICE → j1.a)
            return self.send_android_voice(to, data)
        if _mp4_has_video(data):
            # a picked video (j1.y → pk8.i0 / pk8.e0): transcoded, flow V1 only here
            return self.send_android_video(to, data)
        raise MediaUnsupported(SEND_DISABLED["android"] + " This file is neither an image nor an MP4 / M4A "
                               "audio file: send it as a file (as_file=True), as the app's file picker does.")

    def send_images(self, to: str, items: list[bytes], original: bool, names: list[str] | None = None) -> list[dict]:
        """Several images as one group (Mac: send_mac_images; Android: send_android_images)."""
        if self.platform == "mac":
            return self.send_mac_images(to, items, names, "original" if original else "standard")
        if self.platform != "android":
            raise MediaUnsupported("image groups are implemented for LINE for Mac and LINE for Android only")
        return self.send_android_images(to, items, original)

    # Mac (module doc, MAC FILE UPLOAD; AUDIT_MAC_MEDIA §5, §7, §9, §10–§13)

    def send_mac(self, to: str, data: bytes, name: str, as_file: bool = False,
                 photo_resolution: str = "original") -> dict:
        """MediaCheck (0x10028703c, mac_classify) decides the message: IMAGE (§7), VIDEO / AUDIO
        (§10) or FILE (§5, §11); then the media flow of that content type (1 legacy upload, 2
        encrypted upload + E2EE sendMessage)."""
        item = self._mac_prepare(to, data, name, as_file, photo_resolution)
        return self._mac_send_item(to, item, self._mac_flow_checked(to, item))

    def send_mac_images(self, to: str, items: list[bytes], names: list[str] | None = None,
                        photo_resolution: str = "original") -> list[dict]:
        """Several files dropped / picked at once (AUDIT_MAC_MEDIA §12). Every item is classified
        first (ChatMessageSender sends only when no item is still being prepared, 0x100c92aa4);
        then, when grouping is on (setting multipleImageGrouping, default off, or configMap
        function.chatroom.multiple.image.grouping = Y, 0x100c90cd4 / 0x100305204), consecutive
        still images form groups of 2..10 (mac_group_plan). Items go out one after another in
        order (the auto-resend queue pauses after a group's first image until its GID is known,
        setPauseReason 4 at 0x101cf6288)."""
        if not items:
            raise ValueError("no files")
        names = list(names or [])
        if names and len(names) != len(items):
            raise ValueError("names must match items")
        if not names:
            names = [f"image{i + 1}" for i in range(len(items))]
        prepared = [self._mac_prepare(to, d, n, False, photo_resolution) for d, n in zip(items, names)]
        flows = [self._mac_flow_checked(to, it) for it in prepared]
        groups = []
        # 0x100c90cd4: Square chat types (0x10033caf8) read their own configMap key (0x100305274)
        group_flag = MAC_SQUARE_GROUP_FLAG if _mac_is_square(to) else MAC_GROUP_FLAG
        if str(self._mac_config_map().get(group_flag) or "").lower() == "y":
            groups = mac_group_plan([it["plan"]["kind"] == "image" and not it["plan"]["animated"]
                                     for it in prepared])
        member = {}
        for g in groups:
            for seq, idx in enumerate(g, 1):
                member[idx] = (g[0], seq, len(g))
        results, gids = [], {}
        for i, it in enumerate(prepared):
            group = None
            if i in member:
                first, seq, total = member[i]
                group = {"GID": gids.get(first, MAC_GROUP_FIRST_GID), "GSEQ": str(seq), "GTOTAL": str(total)}
            try:
                res = self._mac_send_item(to, it, flows[i], group=group)
            except Exception as e:
                if results:
                    raise RuntimeError(f"item {i + 1} of {len(prepared)} failed ({e}); already sent: "
                                       f"{[r.get('id') for r in results]}") from e
                raise
            if group is not None and member[i][1] == 1:
                # flow 1: OBS x-line-message-gid (0x101fcb7f0); flow 2: the sendMessage response's
                # contentMetadata GID (SendMessageTask::onSendMessage 0x101fbe5f8 → 0x101cff1bc →
                # replaceMessageLocalGroupId 0x101cf32f0, AUDIT_MAC_MEDIA §17.2)
                gid = res.get("gid")
                if not gid or gid == MAC_GROUP_FIRST_GID:
                    where = "OBS answered without x-line-message-gid" if flows[i] == 1 else \
                        "the sendMessage response carried no contentMetadata GID"
                    raise RuntimeError(f"the group's first image was sent (id {res.get('id')}) but {where}, so the "
                                       "rest cannot join its group (the app keeps them queued, pause reason 4); "
                                       "nothing more was sent")
                gids[i] = gid
            if group is not None:
                res["group"] = group
            results.append(res)
        return results

    def _mac_prepare(self, to: str, data: bytes, name: str, as_file: bool, photo_resolution: str) -> dict:
        # Square chats (m…, isSquareChat 0x101ce785c) go through the same flow-1 upload with svc "g2"
        # (AUDIT_MAC_SQUARE §11); Square threads (t…) are not sent.
        if not to or to[:1].lower() not in ("u", "c", "r", "m"):
            raise MediaUnsupported("only user / group / room / Square chats (u… / c… / r… / m…) are supported "
                                   "(Square threads are not)")
        if not data:
            raise ValueError("file is empty")                 # "[MediaCheck] : file size = 0"
        if len(data) > MAC_FILE_MAX_BYTES:                   # "[MediaCheck] : FILE SIZE LIMIT" (opts+0x08)
            raise ValueError(f"file is larger than {MAC_FILE_MAX_BYTES // (1024 * 1024)} MB")
        plan = mac_classify(data, name)
        if as_file and (plan.get("format") or plan["kind"] in ("image", "video", "audio")):
            raise MediaUnsupported("LINE for Mac has no \"send as file\": MediaCheck classifies every dropped / "
                                   "picked file itself (images, video and audio included); nothing was sent")
        if plan["kind"] == "image" and photo_resolution != "original":
            raise MediaUnsupported("LINE for Mac sends the standard-quality copy only after the user changes the "
                                   "photo setting chat_image_quality (default 0 = original, 0x1004f06bc); that "
                                   "path (flags 0x1a0, 0x10028ba44 → 0x10028913c: decode, EXIF rotation, scale, "
                                   "JPEG <UUID>.jpg) is not traced to the byte, so only \"original\" is sent")
        return {"plan": plan, "data": data, "name": name}

    def _mac_flow_checked(self, to: str, item: dict) -> int:
        """The media flow for the item's content type, and the refusals that are decided before any
        upload."""
        kind = item["plan"]["kind"]
        ct = {"image": CT_IMAGE, "video": CT_VIDEO, "audio": CT_AUDIO}.get(kind, CT_FILE)
        flow = self.mac_media_message_flow(to, ct)
        if kind == "video" and str(self._mac_config_map().get(MAC_TRANSCODE_FLAG) or "").lower() == "y":
            # shouldTranscode (0x100c9c698) → 0x100c9c85c in flow 1 and 2 (§18.5-3): decide before any upload
            if not mac_ff("ffmpeg") or not mac_ff("ffprobe"):
                raise MediaUnsupported("LINE for Mac checks / transcodes videos with AVFoundation when configMap "
                                       "function.video.transcoding is Y (0x1001f4a0c / 0x1001f4190); doing that "
                                       + MAC_FF_MISSING + "; nothing was sent")
            policy = mac_video_policy(self._mac_config_map().get(MAC_VIDEO_POLICY_KEY))
            probe = mac_video_probe(item["data"], mac_upload_name(item["name"]))
            tplan = mac_video_transcode_plan(mac_upload_name(item["name"]), probe, policy)
            why = mac_video_transcode_refusal(probe, tplan) if tplan else None
            if why:
                raise MediaUnsupported("LINE for Mac would transcode this video first (configMap "
                                       f"function.video.transcoding = Y), but {why}; nothing was sent")
            item["video_transcode"] = {"plan": tplan, "policy": policy, "probe": probe}
        if kind == "video" and flow == 2:
            if not mac_ff("ffmpeg") or not mac_ff("ffprobe"):
                raise MediaUnsupported("LINE for Mac would send this video with the encrypted media flow (flow 2), "
                                       "which uploads an AVFoundation thumbnail frame (0x100c9bbd4 / 0x1001f6a80); "
                                       "making that frame " + MAC_FF_MISSING + "; nothing was sent")
            self._mac_e2ee_ready(to, CT_VIDEO, "video")
        if kind == "audio" and flow == 2:
            if str(self._mac_config_map().get(MAC_TRANSCODE_FLAG) or "").lower() != "y":
                raise MediaUnsupported("LINE for Mac would send this audio file with the encrypted media flow (flow 2) "
                                       "while configMap function.video.transcoding is not Y: then checkMediaInfo's "
                                       "audio branch (0x100c9ae1c) goes ready without encryptContent, so the app's "
                                       "sendMessage would carry no OID (a broken message); nothing was sent")
            if not mac_ff("ffmpeg") or not mac_ff("ffprobe"):
                raise MediaUnsupported("LINE for Mac would check / transcode this audio file with AVFoundation before "
                                       "the encrypted upload (0x1001f4a0c / 0x1001f4190); doing that "
                                       + MAC_FF_MISSING + "; nothing was sent")
            self._mac_e2ee_ready(to, CT_AUDIO, "audio")
        return flow

    def _mac_send_item(self, to: str, item: dict, flow: int, group: dict | None = None) -> dict:
        plan, data, name = item["plan"], item["data"], item["name"]
        kind = plan["kind"]
        fname = mac_upload_name(name)
        if kind == "image":
            if flow == 2:
                return self._send_mac_image_flow2(to, fname, plan, group=group)
            return self._send_mac_upload(to, CT_IMAGE, fname, plan["upload_name"], plan["body"], plan,
                                         group=group)
        tplan = (item.get("video_transcode") or {}).get("plan") if kind == "video" else None
        if kind == "video" and flow == 2:
            return self._send_mac_video_flow2(to, fname, data, plan, tplan)
        if tplan:
            return self._send_mac_video_flow1_transcoded(to, fname, data, plan, tplan)
        if kind == "audio" and flow == 2:
            return self._send_mac_audio_flow2(to, fname, data, plan)
        if kind in ("video", "audio"):
            return self._send_mac_upload(to, CT_VIDEO if kind == "video" else CT_AUDIO, fname, fname, data, plan)
        if flow == 2:
            return self._send_mac_file_flow2(to, fname, data, plan)
        return self._send_mac_upload(to, CT_FILE, fname, fname, data, plan)

    def _send_mac_upload(self, to: str, content_type: int, fname: str, upload_name: str, body_bytes: bytes,
                         plan: dict | None, group: dict | None = None) -> dict:
        """One flow-1 upload (UploadContentTask::uploadContent): POST /r/talk/m/reqseq multipart.
        A grouped image adds X-Talk-Meta (mac_group_talk_meta of GID / GSEQ / GTOTAL) before
        X-Line-Mid (startUpload 0x1020277ec).
        Square chat (m…, AUDIT_MAC_SQUARE §11): svc "g2" (0x101d29f5c) → POST /r/g2/m/reqseq, tomid =
        squareChatMid; the same meta string goes into the X-Square-Meta param instead (0x10201f4ec
        strcmp svc "g2" → 0x10201f510), so the header is X-Square-Meta (0x10202790c, only when
        non-empty, i.e. only for a grouped image); everything else is identical."""
        square = _mac_is_square(to)
        what = {CT_IMAGE: "image", CT_VIDEO: "video", CT_AUDIO: "audio"}.get(content_type, "file")
        seq_of = getattr(self.c, "_send_message_seq", None)
        if seq_of is None:
            raise MediaUnsupported(f"sending a {what} needs the client's reqSeq counter (the one sendMessage uses)")
        seq = int(seq_of())
        if content_type == CT_IMAGE:
            params = mac_image_params_json(fname, seq, to)
        elif content_type in (CT_VIDEO, CT_AUDIO):
            params = mac_av_params_json(what, fname, seq, to, int((plan or {}).get("duration_ms") or 0))
        else:
            params = mac_file_params_json(fname, seq, to)
        body, multipart_type = mac_multipart(params, upload_name, body_bytes)
        headers = {}
        if group:
            headers["x-square-meta" if square else "x-talk-meta"] = mac_group_talk_meta(group)
        headers.update({"x-line-mid": "", "x-line-access": self._obs_token(), "connection": "Keep-Alive",
                        "content-type": multipart_type, **self._identity()})
        lal = self._mac_lal()
        if lal:
            headers["x-lal"] = lal
        headers["accept-encoding"] = "gzip, deflate"
        path = MAC_SQUARE_UPLOAD_PATH if square else MAC_LEGACY_UPLOAD_PATH
        r = self.http.request("POST", OBS_BASE + path, headers=headers, content=body)
        if r.status_code == 401:
            self._drop_token()
            raise PermissionError("OBS rejected the upload (401); the token was dropped, nothing was retried")
        if r.status_code != 201:                         # onContentUploaded 0x101fcb594: success == 201
            # upload done 0x102025fac reads x-line-obs-talk-exception and x-line-obs-square-exception
            exc = _header_ci(r.headers, "x-line-obs-talk-exception") or \
                _header_ci(r.headers, "x-line-obs-square-exception")
            raise RuntimeError(f"OBS upload failed: HTTP {r.status_code}" + (f" ({exc})" if exc else ""))
        oid = _header_ci(r.headers, "x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload answered 201 without x-obs-oid (no message id)")
        out = {"id": oid, "flow": 1, "content_type": content_type, "name": fname, "contentMetadata": {},
               "reqseq": seq, "gid": _header_ci(r.headers, "x-line-message-gid"),
               "notes": [f"sent like LINE for Mac flow 1: one multipart POST to {path}; the server "
                         "creates the message (its id is the x-obs-oid answer), no sendMessage"]}
        if plan and content_type == CT_IMAGE:
            out.update(upload_name=upload_name, animated=plan["animated"], width=plan["width"],
                       height=plan["height"])
        elif content_type in (CT_VIDEO, CT_AUDIO):
            out["duration_ms"] = plan["duration_ms"]
        elif plan and plan.get("format"):
            out["notes"].append(f"an image sent as FILE like the app does ({plan['reason']})")
        elif plan and plan.get("reason"):
            out["notes"].append(f"sent as FILE like the app does ({plan['reason']})")
        return out

    def _mac_obs_post(self, path: str, params_json: str, upload_name: str, data: bytes) -> str:
        """startUpload (0x102026d70) for one resource: multipart POST, same headers as flow 1;
        201 + x-obs-oid required (0x101fcb594 / 0x102025fac). Returns the oid."""
        body, multipart_type = mac_multipart(params_json, upload_name, data)
        headers = {"x-line-mid": "", "x-line-access": self._obs_token(), "connection": "Keep-Alive",
                   "content-type": multipart_type, **self._identity()}
        lal = self._mac_lal()
        if lal:
            headers["x-lal"] = lal
        headers["accept-encoding"] = "gzip, deflate"
        r = self.http.request("POST", OBS_BASE + path, headers=headers, content=body)
        if r.status_code == 401:
            self._drop_token()
            raise PermissionError("OBS rejected the upload (401); the token was dropped, nothing was retried")
        if r.status_code != 201:
            raise RuntimeError(f"OBS upload failed: HTTP {r.status_code}"
                               + (f" ({_header_ci(r.headers, 'x-line-obs-talk-exception')})"
                                  if _header_ci(r.headers, "x-line-obs-talk-exception") else ""))
        oid = _header_ci(r.headers, "x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload answered 201 without x-obs-oid")
        return oid

    def _send_mac_image_flow2(self, to: str, fname: str, plan: dict, group: dict | None = None) -> dict:
        """LINE for Mac flow 2 for an image (AUDIT_MAC_MEDIA §7.5, §8, §9):
          key       32 random bytes, base64 (0x100c95a8c / 0x1013b0b90)
          encrypt   the processed copy and the 267×339 (×2) JPEG q95 preview with the same key
                    (encryptContent 0x100c95444, E2EEUtil 0x1013b0cfc / 0x1013b1e68)
          upload 1  POST /r/talk/emi/reqid-<UUID> name = fileName, file "<copy>_<UUID>_encrypted"
          upload 2  POST /r/talk/emi/<OID>__ud-preview name = file = "<sha1[1:]>_<UUID>_encrypted"
                    (the preview's local cache name, 0x102011a6c, §9.1)
          message   sendMessage (SendMessageTask::sendContentMessage → encryptAndSend, the text
                    path): contentType 1, MEDIA_CONTENT_INFO / e2eeVersion / SID / FILE_SIZE / OID,
                    E2EE body {"keyMaterial","fileName"} (NativeE2EE.encrypt_message).
        Chats that would not encrypt are refused before the upload (the app would send the media
        message in plain text there; that path is not confirmed)."""
        import uuid
        e2ee = getattr(self.c, "e2ee", None)
        available = getattr(self.c, "e2ee_available", None)
        if not e2ee or not available or not available():
            raise MediaUnsupported("flow 2 image to a client without Letter Sealing: the app's plain-text media "
                                   "send is not confirmed; nothing was sent")
        stored = getattr(e2ee, "_stored_info", None)
        if stored is not None:
            decided, info = stored(to)
            if decided and (not info or CT_IMAGE not in (info.get("allowedTypes") or ())):
                raise MediaUnsupported("this chat does not encrypt images (Letter Sealing off / not negotiated for "
                                       "images): the app's plain-text media send is not confirmed; nothing was sent")
        if not hasattr(self.c, "send_message"):
            raise MediaUnsupported("sending a flow-2 image needs the client's sendMessage")
        km = mac_new_key_material()
        enc, _ = mac_encrypt_resource(plan["body"], km)
        thumb = mac_preview_jpeg(plan["body"])
        enc_thumb, _ = mac_encrypt_resource(thumb, km)
        local_id = "l" + str(uuid.uuid4()).upper()                     # the send item's local id (0x1002f4bac)
        main_name = mac_encrypted_path_name(plan["upload_name"])
        oid = self._mac_obs_post(f"/r/talk/emi/reqid-{str(uuid.uuid4()).upper()}",
                                 mac_encrypted_params_json(fname), main_name, enc)
        prev_name = mac_preview_encrypted_name(local_id)
        self._mac_obs_post(f"/r/talk/emi/{oid}__ud-preview", mac_encrypted_params_json(prev_name), prev_name,
                           enc_thumb)
        info = e2ee.negotiate(to)                                       # what encryptE2EEMessageInternal asks first
        if not info or CT_IMAGE not in (info.get("allowedTypes") or ()):
            raise MediaUnsupported(f"uploaded (OID {oid}) but this chat does not encrypt images; the app's plain-text "
                                   "media send is not confirmed, so no message was sent")
        meta = mac_image_flow2_metadata(plan, fname, len(plan["body"]), oid)
        if group is not None:
            # GSEQ / GTOTAL (createContentMetadata, §8.3), GID in the metadata for flow ≠ 1
            # (updateMessageGroupId 0x101cf652c): "0" for the first image, then the first
            # message's GID (§17.2); sendMessage writes the map sorted (std::map), so order is moot
            meta.update({"GSEQ": group["GSEQ"], "GTOTAL": group["GTOTAL"], "GID": group["GID"]})
        meta["ENC_KM"] = km                                             # E2EE body keyMaterial (0x101d23628)
        meta["FILE_NAME"] = plan.get("file_name") or fname              # E2EE body fileName (contentInfo)
        sent = self.c.send_message(to, None, content_type=CT_IMAGE, metadata=meta, plain_drop=("FILE_NAME",))
        gid = (sent.get("responseContentMetadata") or {}).get("GID") if group is not None else None
        return {"id": sent.get("id"), "flow": 2, "content_type": CT_IMAGE, "name": fname, "oid": oid, "gid": gid,
                "contentMetadata": sent.get("contentMetadata"), "upload_name": main_name,
                "preview_name": prev_name, "animated": plan["animated"], "width": plan["width"],
                "height": plan["height"],
                "notes": ["sent like LINE for Mac flow 2: two encrypted uploads (main, preview), then an E2EE "
                          "sendMessage; the preview JPEG is Pillow's, not Qt's (same size / quality)"]}

    def _mac_e2ee_ready(self, to: str, content_type: int, what: str):
        e2ee = getattr(self.c, "e2ee", None)
        available = getattr(self.c, "e2ee_available", None)
        if not e2ee or not available or not available():
            raise MediaUnsupported(f"flow 2 {what} to a client without Letter Sealing: the app's plain-text media "
                                   "send is not confirmed; nothing was sent")
        stored = getattr(e2ee, "_stored_info", None)
        if stored is not None:
            decided, info = stored(to)
            if decided and (not info or content_type not in (info.get("allowedTypes") or ())):
                raise MediaUnsupported(f"this chat does not encrypt {what}s (Letter Sealing off / not negotiated): "
                                       "the app's plain-text media send is not confirmed; nothing was sent")
        if not hasattr(self.c, "send_message"):
            raise MediaUnsupported(f"sending a flow-2 {what} needs the client's sendMessage")
        return e2ee

    def _send_mac_file_flow2(self, to: str, fname: str, data: bytes, plan: dict) -> dict:
        """LINE for Mac flow 2 for a FILE (AUDIT_MAC_MEDIA §11):
          key       32 random bytes (0x100c95a8c)
          encrypt   checkMediaInfo kind 5 / flow 2 → encryptContent(item, resource 0, kind 5, path,
                    {}) (0x100d012a8 / 0x100d00874): no hash (kind ≠ 1), one resource
          upload    POST /r/talk/emf/reqid-<UUID>, name = fileName, file "<baseName>_<UUID>_encrypted"
                    (uploadEncryptedContent 0x101fca7a4); 201 + x-obs-oid → OID
          message   sendMessage contentType 14, e2eeVersion / SID emf / FILE_SIZE / OID, E2EE body
                    {"keyMaterial","fileName"}."""
        import uuid
        e2ee = self._mac_e2ee_ready(to, CT_FILE, "file")
        km = mac_new_key_material()
        enc, _ = mac_encrypt_resource(data, km)
        enc_name = mac_encrypted_path_name(fname)
        oid = self._mac_obs_post(f"/r/talk/emf/reqid-{str(uuid.uuid4()).upper()}",
                                 mac_encrypted_params_json(fname), enc_name, enc)
        info = e2ee.negotiate(to)
        if not info or CT_FILE not in (info.get("allowedTypes") or ()):
            raise MediaUnsupported(f"uploaded (OID {oid}) but this chat does not encrypt files; the app's plain-text "
                                   "media send is not confirmed, so no message was sent")
        meta = mac_file_flow2_metadata(len(data), oid)
        meta["ENC_KM"] = km
        meta["FILE_NAME"] = fname
        sent = self.c.send_message(to, None, content_type=CT_FILE, metadata=meta, plain_drop=("FILE_NAME",))
        out = {"id": sent.get("id"), "flow": 2, "content_type": CT_FILE, "name": fname, "oid": oid,
               "contentMetadata": sent.get("contentMetadata"), "upload_name": enc_name,
               "notes": ["sent like LINE for Mac flow 2: one encrypted upload, then an E2EE sendMessage"]}
        if plan.get("reason"):
            out["notes"].append(f"sent as FILE like the app does ({plan['reason']})")
        return out

    def _transcode_mac_video(self, data: bytes, fname: str, tplan: dict, local_id: str) -> tuple[bytes, str, dict]:
        """The export (mac_video_transcode) to "<Caches>/l<UUID>.mp4" ("%1%2.%3", §17.1), then
        MediaCheck of the result (0x100d031cc → 0x100d03354): it must be a video again."""
        body = mac_video_transcode(data, fname, tplan)
        out_name = f"{local_id}.{MAC_VIDEO_EXT}"
        check = mac_classify(body, out_name)
        if check.get("kind") != "video":
            raise MediaUnsupported("the transcoded video did not classify as video again; nothing was sent")
        return body, out_name, check

    def _send_mac_video_flow1_transcoded(self, to: str, fname: str, data: bytes, plan: dict, tplan: dict) -> dict:
        """Flow 1 with configMap function.video.transcoding = Y (§18.5-3): checkMediaInfo → shouldTranscode
        → 0x100c9c85c; the success callback only replaces contentInfo's path (0x100d036a0), so the
        upload is the output, params name = basename = "l<UUID>.mp4" (no contentInfo fileName,
        §10.3) and audlen / duration stay the original's (contentInfo +0x18..+0x34 not rewritten)."""
        import uuid
        local_id = "l" + str(uuid.uuid4()).upper()                     # the send item's local id (0x1002f4bac)
        body, out_name, _ = self._transcode_mac_video(data, fname, tplan, local_id)
        out = self._send_mac_upload(to, CT_VIDEO, out_name, out_name, body, plan)
        out.update(source_name=fname, transcoded=tplan, size=len(body))
        out["notes"].append("transcoded first like the app (configMap function.video.transcoding = Y): ffmpeg made "
                            "a similar H.264 / AAC MP4 to the app's AVAssetWriter settings (bytes differ)")
        return out

    def _send_mac_video_flow2(self, to: str, fname: str, data: bytes, plan: dict, tplan: dict | None = None) -> dict:
        """LINE for Mac flow 2 for a VIDEO (AUDIT_MAC_MEDIA §15.1, §15.2):
          thumbnail mac_video_thumbnail (VideoThumbnail 0x1001f6a80); failure → refused (the app
                    would send a FILE instead, 0x100d02eac)
          key       32 random bytes (0x100c95a8c)
          encrypt   thumbnail: encryptContent(item, 1, kind 3) — no hash; the original file (any
                    container, not copied): encryptContent(item, 0, kind 1) — hashed, plus the
                    "_hash" file of chunk SHA-256s (0x100d0283c)
          upload 1  POST /r/talk/emv/reqid-<UUID>: name = file = "<baseName>_<UUID>_encrypted" (the
                    video item has no contentInfo fileName, 0x101fcaa6c → basename, 0x102029900)
          upload 2  POST /r/talk/emv/<OID>__ud-preview: name = file = sha1("obs.line-apps.com/r/talk/
                    emv/l<UUID>")[1:] + "_<UUID>_encrypted"
          upload 3  POST /r/talk/emv/<OID>__ud-hash: name = file = "<baseName>_<UUID>_hash"
                    (resourceList 0x100c95cf0: main first, then preview, then hash)
          message   sendMessage contentType 2, e2eeVersion / SID emv / DURATION / FILE_SIZE / OID,
                    E2EE body {"keyMaterial"}.
        With a transcode plan (§18.5-3): the thumbnail is still made from the original (before
        shouldTranscode, 0x100d0283c → 0x100d029e8); the main / hash resources are the output
        "l<UUID>.mp4" (same local id as the thumbnail name), DURATION / FILE_SIZE from its new
        MediaCheck info."""
        import uuid
        e2ee = self._mac_e2ee_ready(to, CT_VIDEO, "video")
        thumb = mac_video_thumbnail(data, fname, plan.get("seconds", plan["duration_ms"] / 1000.0))
        local_id = "l" + str(uuid.uuid4()).upper()                     # the send item's local id (0x1002f4bac)
        body, src_name, duration_ms = data, fname, plan["duration_ms"]
        if tplan:
            body, src_name, check = self._transcode_mac_video(data, fname, tplan, local_id)
            duration_ms = check["duration_ms"]
        km = mac_new_key_material()
        enc, hashes_ = mac_encrypt_resource(body, km, with_hash=True)
        enc_thumb, _ = mac_encrypt_resource(thumb, km)
        main_name = mac_encrypted_path_name(src_name)
        hash_name = mac_encrypted_path_name(src_name, hash_file=True)
        prev_name = mac_preview_encrypted_name(local_id, "emv")
        oid = self._mac_obs_post(f"/r/talk/emv/reqid-{str(uuid.uuid4()).upper()}",
                                 mac_encrypted_params_json(main_name), main_name, enc)
        try:
            self._mac_obs_post(f"/r/talk/emv/{oid}__ud-preview", mac_encrypted_params_json(prev_name), prev_name,
                               enc_thumb)
            self._mac_obs_post(f"/r/talk/emv/{oid}__ud-hash", mac_encrypted_params_json(hash_name), hash_name,
                               hashes_)
        except Exception as e:
            # "sub resource upload failed": the app clears reqId / OID and does not send (0x101fcce30)
            raise RuntimeError(f"the video was uploaded (OID {oid}) but a sub resource failed ({e}); no message "
                               "was sent") from e
        info = e2ee.negotiate(to)
        if not info or CT_VIDEO not in (info.get("allowedTypes") or ()):
            raise MediaUnsupported(f"uploaded (OID {oid}) but this chat does not encrypt videos; the app's "
                                   "plain-text media send is not confirmed, so no message was sent")
        meta = mac_video_flow2_metadata(duration_ms, len(body), oid)
        meta["ENC_KM"] = km                                             # E2EE body keyMaterial only
        sent = self.c.send_message(to, None, content_type=CT_VIDEO, metadata=meta)
        out = {"id": sent.get("id"), "flow": 2, "content_type": CT_VIDEO, "name": fname, "oid": oid,
               "contentMetadata": sent.get("contentMetadata"), "upload_name": main_name,
               "preview_name": prev_name, "hash_name": hash_name, "duration_ms": duration_ms,
               "thumbnail_size": len(thumb),
               "notes": ["sent like LINE for Mac flow 2: three encrypted uploads (video, thumbnail, hash), then an "
                         "E2EE sendMessage; the thumbnail frame / size / JPEG layout follow AVFoundation, the "
                         "pixels are ffmpeg + Pillow's"]}
        if tplan:
            out.update(transcoded=tplan, size=len(body))
            out["notes"].append("transcoded first like the app (configMap function.video.transcoding = Y): ffmpeg "
                                "made a similar H.264 / AAC MP4 to the app's AVAssetWriter settings (bytes differ); "
                                "the thumbnail is from the original")
        return out

    def _send_mac_audio_flow2(self, to: str, fname: str, data: bytes, plan: dict) -> dict:
        """LINE for Mac flow 2 for an AUDIO file (AUDIT_MAC_MEDIA §15.2, §15.3, §17.1); reached only
        with configMap function.video.transcoding = Y (otherwise refused in _mac_flow_checked):
          check     mac_audio_transcode_plan (0x1001f4a0c): a small ".m4a" is kept as is
                    (0x100c9fb04 → 0x100d03f70); anything else is exported to M4A / AAC mono
                    ≤ 16 kHz, ≤ 16 kbit/s (0x1001f4190), output "<Caches>/l<UUID>.m4a" ("%1%2.%3"
                    0x100d018f0: Caches dir + "/", the item's local id, "m4a")
          recheck   MediaCheck of the result replaces the info (0x100d03238 / 0x100d03354)
          encrypt   encryptContent(item, 0, kind, path) — audio: no preview, no hash
          upload    POST /r/talk/ema/reqid-<UUID>: name = file = "<baseName>_<UUID>_encrypted"
                    (no contentInfo fileName → basename of the encrypted file, §15.2), baseName
                    "l<UUID>" after a transcode, else the original's
          message   sendMessage contentType 3, e2eeVersion / SID ema / DURATION / FILE_SIZE / OID,
                    E2EE body {"keyMaterial"}."""
        import uuid
        e2ee = self._mac_e2ee_ready(to, CT_AUDIO, "audio")
        bitrate, rate = mac_audio_probe(data, fname)
        tplan = mac_audio_transcode_plan(fname, bitrate, rate)
        body, src_name, duration_ms = data, fname, plan["duration_ms"]
        if tplan is not None:
            local_id = "l" + str(uuid.uuid4()).upper()                 # the send item's local id (0x1002f4bac)
            body = mac_audio_transcode(data, fname, tplan)
            src_name = f"{local_id}.{MAC_AUDIO_EXT}"
            check = mac_classify(body, src_name)
            if check.get("kind") != "audio":
                raise MediaUnsupported("the transcoded audio did not classify as audio again; nothing was sent")
            duration_ms = check["duration_ms"]
        km = mac_new_key_material()
        enc, _ = mac_encrypt_resource(body, km)
        main_name = mac_encrypted_path_name(src_name)
        oid = self._mac_obs_post(f"/r/talk/ema/reqid-{str(uuid.uuid4()).upper()}",
                                 mac_encrypted_params_json(main_name), main_name, enc)
        info = e2ee.negotiate(to)
        if not info or CT_AUDIO not in (info.get("allowedTypes") or ()):
            raise MediaUnsupported(f"uploaded (OID {oid}) but this chat does not encrypt audio; the app's "
                                   "plain-text media send is not confirmed, so no message was sent")
        meta = mac_audio_flow2_metadata(duration_ms, len(body), oid)
        meta["ENC_KM"] = km                                             # E2EE body keyMaterial only
        sent = self.c.send_message(to, None, content_type=CT_AUDIO, metadata=meta)
        return {"id": sent.get("id"), "flow": 2, "content_type": CT_AUDIO, "name": fname, "oid": oid,
                "contentMetadata": sent.get("contentMetadata"), "upload_name": main_name,
                "duration_ms": duration_ms, "transcoded": tplan,
                "notes": ["sent like LINE for Mac flow 2: one encrypted upload (ema), then an E2EE sendMessage"
                          + ("; the M4A was made by ffmpeg to AVFoundation's export settings (bytes differ)"
                             if tplan else "")]}

    def _android_upload(self, path: str, params_json: str, content_type: str, body: bytes,
                        meta: list[tuple[str, str]] | None = None) -> httpx.Response:
        """One OBS upload as v44.r: headers per android_upload_headers, raw body. A 401 drops the
        OBS token (v44.f.f(): f68.a.b()) and the caller uploads once more with a new one (h51.z.b()
        for V1, h51.m.c() for V2 main file and preview); nothing else is retried (h44.a.k() passes
        retry = FALSE). Raises unless 200 / 201 (v44.r.k())."""
        ident = self._identity()
        lal = self.c.device.headers()["x-lal"]       # mj8.d.a(), the same value as on legy
        r = None
        for attempt in (1, 2):
            headers = android_upload_headers(params_json, content_type, lal=lal, token=self._obs_token(),
                                             app=ident["x-line-application"], ua=ident["user-agent"], meta=meta)
            r = self.http.request("POST", OBS_BASE + path, headers=headers, content=body)
            if r.status_code != 401:
                break
            self._drop_token()                       # f68.a.b() → vd8.c.a()
        if r.status_code == 401:
            raise PermissionError("OBS rejected the upload twice (401); the token was dropped")
        if r.status_code not in ANDROID_UPLOAD_OK:
            raise RuntimeError(f"OBS upload failed: HTTP {r.status_code}")
        return r

    def _check_chat(self, to: str) -> None:
        if not to or to[:1] not in ("u", "c", "r", "m", "t"):
            raise MediaUnsupported("only user / group / room chats (u… / c… / r…) and Square chats / threads "
                                   "(m… / t…) are supported")

    def _obs_lookup(self, table: str, body: bytes, sid: str = "emi") -> tuple[tuple[str, str] | None, dict | None]:
        """qk8.c.b(file) (V1) / qk8.c.a(file, sid) (V2) on the file the app hashes (the processed
        image; a video's original): the key (sampled hash, full hash) and the cached row, or None
        (no row, or for V2 a row whose space_id is not `sid`)."""
        state = getattr(self.c, "state", None)
        sampled = android_sampled_hash(body)
        if sampled is None or state is None or not hasattr(state, "obs_cache_find"):
            return None, None
        key = (sampled, android_file_hash(body))
        row = state.obs_cache_find(table, *key)
        if row is not None and table == ANDROID_OBS_V2_TABLE and row.get("space_id") != sid:
            row = None
        return key, row

    def _obs_store(self, table: str, key: tuple[str, str] | None, row: dict) -> None:
        state = getattr(self.c, "state", None)
        if key and state is not None and hasattr(state, "obs_cache_put"):
            state.obs_cache_put(table, {"file_hash": key[1], "sampled_data_hash": key[0], **row})

    def _legy_copy(self, path: str, body_json: str, meta: list[tuple[str, str]] | None):
        """One copy.obs request as s44.c (LEGY channel): POST https://<legy host>/oa<OBS path> on the
        legy connection (bb0.h.c, the client legy calls use), headers per android_copy_headers,
        body US-ASCII. Returns the response."""
        t = getattr(self.c, "t", None)
        client = getattr(t, "client", None)
        post = getattr(client, "post_exact", None)
        if post is None:
            raise MediaUnsupported("the OBS copy goes over the legy HTTP/2 connection (s44.c); this "
                                   "client's transport cannot send it")
        body = body_json.encode("ascii", "replace")
        ident = self._identity()
        headers = android_copy_headers(len(body), token=self._obs_token(), app=ident["x-line-application"],
                                       ua=ident["user-agent"], meta=meta)
        return post(t.host.rstrip("/") + "/oa" + path, body, headers, timeout=ANDROID_COPY_TIMEOUT_S)

    def _copy(self, build) -> dict:
        """h51.h.a / h51.v.a with v44.g.b: `build()` gives (path, json, meta) with a fresh
        reqid / f54.d each time. 200 → the response headers; 401 → the OBS token is dropped
        (f68.a.b()) and the copy is built and sent once more; a second 401 or any other status →
        _CopyFallback (h51.d.c() then uploads the file). A network error is raised as is (an
        IOException: the send fails, nothing is uploaded)."""
        for attempt in (1, 2):
            path, body_json, meta = build()
            r = self._legy_copy(path, body_json, meta)
            if r.status_code == 200:
                return r.headers
            if r.status_code != 401:
                raise _CopyFallback(f"copy.obs answered HTTP {r.status_code}")
            self._drop_token()
        raise _CopyFallback("copy.obs answered 401 twice")

    def _copy_v2(self, row: dict, server_message_id: str, sid: str = "emi") -> str:
        """h51.h (ObsEncryptionContentCopier) → new OID (x-obs-oid, "" when missing)."""
        src_oid = row["object_id"]

        def build():
            token = self._obs_token()
            dst_oid = android_v2_reqid()             # h51.i.a(): "reqid-" + UUID
            meta = [("X-Talk-Meta", talk_meta(server_message_id, "android"))]   # u41.a.a(serverMessageId)
            relay_h = [("X-Line-Access", token), *meta]
            js = android_copy_body("talk", sid, src_oid, relay_h,
                                   [("srcSvcCode", "talk"), ("srcOid", src_oid), ("srcSid", sid)],
                                   relay_h, [("dstSvcCode", "talk"), ("dstOid", dst_oid), ("dstSid", sid)])
            return android_v2_upload_path(sid, dst_oid) + "/copy.obs", js, meta
        return _header_ci(self._copy(build), "x-obs-oid") or ""

    def _copy_v1(self, row: dict, to: str, local_id: int, meta: list[tuple[str, str]] | None,
                 obs_type: str = "image", extra: list[tuple[str, str]] | None = None) -> dict:
        """h51.v (ObsPlainContentCopier) with h51.x.a's f54.d → response headers. dst params
        reqseq, oid, tomid, type (e54.b value: "image" / "video" / "file", jd8 e54/b.java:9-12),
        then `extra` (video: duration, jd5 h51/x.java:135-137)."""
        mid = getattr(self.c, "mid", None) or ""

        def build():
            token = self._obs_token()
            relay_h = [("X-Line-Access", token), ("X-Line-Mid", mid)]
            js = android_copy_body("g2" if int(row.get("chat_type") or 0) == 1 else "talk", "m", row["obs_id"],
                                   relay_h, [], relay_h + list(meta or []),
                                   [("reqseq", str(int(local_id))), ("oid", "reqseq"), ("tomid", to),
                                    ("type", obs_type), *(extra or [])])
            return android_v1_upload_path(to) + "/copy.obs", js, meta
        return self._copy(build)

    def forward_android_media(self, message: dict, to: str) -> dict:
        """Forward an image (1), video (2), or file (14) message on LINE for Android 26.19.0 via
        server-side OBS copy, without downloading or re-uploading:
          entry     jk8.o.run() (jd13 jk8/o.java:57-88, 183-216, 248-294, 328-348) builds aj8.a
                    with oid = OID (V2) or serverMessageId (V1), bVar = aj8.b(serverMessageId,
                    keyMaterial) when V2 else null, and hi8.j(TALK 1, serverMessageId, FORWARD 0).
          flow      kk8.h0.b() (jd13 kk8/h0.java:797, 848, 872): IMAGE → IMAGE, VIDEO → VIDEO,
                    FILE → VIDEO (x41.a.a).
          routing   h51.d.c() (jd5 h51/d.java:84-119):
                      V1 dst + V1 src (bVar == null) → h51.v (V1 copy.obs on legy /oa/r/talk/m/reqseq/copy.obs,
                        jd5 h51/v.java:77-97, h51/x.java:67-151, e54/b.java:9-12; server creates the message,
                        x-obs-oid = new server message id; no sendMessage RPC).
                      V2 dst + V2 src (bVar != null) → h51.h (V2 copy.obs on legy /oa/r/talk/{emi|emv|emf}/
                        reqid-<uuid>/copy.obs, jd5 h51/h.java:112-187, X-Talk-Meta = source serverMessageId),
                        then pk8.w:81-107 / pk8.e:87-112 / pk8.e0:153-179 → jk8.p1$c.a (jd13 jk8/p1.java:186-200)
                        → kk8.e4 E2EE sendMessage (/S4, seq = local_id, relatedMessageId = src_id,
                        messageRelationType = 0 FORWARD, relatedMessageServiceCode = 1 TALK).
                      Mismatched flow (V1↔V2) or copy HTTP error → h51.d.c returns C0369e and only falls
                        back to uploading a local file if already cached on disk (jk8/o.java never downloads
                        on forward); here we refuse with MediaUnsupported.
        """
        if android_is_square(to):
            raise MediaUnsupported("forwarding media to Square chats is not supported")
        self._check_chat(to)
        ct = int(message.get("contentType") or 0)
        if ct not in (CT_IMAGE, CT_VIDEO, CT_FILE):
            raise MediaUnsupported(f"forwarding content type {ct} is not supported")
        src_id = str(message.get("id") or "")
        if not src_id.isdigit() or int(src_id) <= 0:
            raise ValueError(f"source message has no valid server id: {src_id!r}")
        src_meta = dict(message.get("contentMetadata") or {})
        if src_meta.get("DOWNLOAD_URL") and not src_meta.get("OID"):
            raise MediaUnsupported("bot-hosted external media (DOWNLOAD_URL) cannot be forwarded via OBS copy")

        sid_by_ct = {CT_IMAGE: "emi", CT_VIDEO: "emv", CT_FILE: "emf"}
        expected_sid = sid_by_ct[ct]
        src_is_v2 = bool(src_meta.get("OID") and src_meta.get("SID") in ("emi", "emv", "emf"))

        flow_of = getattr(self.c, "media_message_flow", None)
        flow_ct = CT_VIDEO if ct == CT_FILE else ct         # kk8.h0.b() (jd13 kk8/h0.java:797): FILE uses VIDEO flow
        flow = flow_of(to, flow_ct) if flow_of is not None else FLOW_V1

        if flow == FLOW_V1 and src_is_v2:
            raise MediaUnsupported("cannot forward an encrypted (V2) media message to a plain (V1) chat: "
                                   "OBS copy requires matching flow (jd5 h51/d.java:89-90) and no local file is cached")
        if flow == FLOW_V2 and not src_is_v2:
            raise MediaUnsupported("cannot forward a plain (V1) media message to an encrypted (V2) chat: "
                                   "OBS copy requires matching flow (jd5 h51/d.java:98) and no local file is cached")

        next_id = getattr(self.c, "next_local_message_id", None)
        if next_id is None:
            raise MediaUnsupported("forwarding media needs the client's local message id counter")

        if flow == FLOW_V1:
            local_id = int(next_id())
            obs_type = {CT_IMAGE: "image", CT_VIDEO: "video", CT_FILE: "file"}[ct]
            extra = None
            if ct == CT_VIDEO and src_meta.get("DURATION"):
                try:
                    dur = int(src_meta["DURATION"])
                    if dur > 0:
                        extra = [("duration", str(dur))]
                except (TypeError, ValueError):
                    pass
            try:
                hdrs = self._copy_v1({"obs_id": src_id, "chat_type": 0}, to, local_id, meta=None,
                                     obs_type=obs_type, extra=extra)
            except _CopyFallback as e:
                raise MediaUnsupported(f"OBS V1 copy failed ({e}); no local file cached to fall back to") from None
            new_id = _header_ci(hdrs, "x-obs-oid") or ""
            local_meta = {k: src_meta[k] for k in ("FILE_NAME", "FILE_SIZE", "DURATION", "MEDIA_CONTENT_INFO")
                          if src_meta.get(k)}
            return {"id": new_id, "createdTime": str(int(time.time() * 1000)), "flow": FLOW_V1,
                    "content_type": ct, "contentMetadata": local_meta, "name": src_meta.get("FILE_NAME"),
                    "notes": ["forwarded via OBS V1 copy.obs"]}

        # Flow V2 (encrypted source → encrypted destination)
        if not src_meta.get("ENC_KM"):
            raise MediaUnsupported("cannot forward encrypted media: source message has no decrypted ENC_KM keyMaterial")
        refusal = getattr(self.c, "v2_media_refusal", lambda *a: None)(to, ct)
        if refusal:
            raise MediaUnsupported(f"cannot forward V2 media to this chat: {refusal}")
        local_id = int(next_id())
        try:
            new_oid = self._copy_v2({"object_id": src_meta["OID"]}, src_id, sid=expected_sid)
        except _CopyFallback as e:
            raise MediaUnsupported(f"OBS V2 copy failed ({e}); no local file cached to fall back to") from None

        # Metadata order follows jk8/p1.java p1$a.b (:107-108), p1.i (:682) / :1585-1590 / :1710, p1$c.a (:188-194)
        meta: dict[str, str] = {}
        if ct == CT_FILE and src_meta.get("FILE_NAME"):
            meta["FILE_NAME"] = str(src_meta["FILE_NAME"])
        if src_meta.get("FILE_SIZE"):
            try:
                fs = int(src_meta["FILE_SIZE"])
                if fs > 0:
                    meta["FILE_SIZE"] = str(fs)
            except (TypeError, ValueError):
                pass
        if ct == CT_IMAGE and src_meta.get("MEDIA_CONTENT_INFO"):
            meta["MEDIA_CONTENT_INFO"] = str(src_meta["MEDIA_CONTENT_INFO"])
        if ct == CT_VIDEO and src_meta.get("DURATION"):
            try:
                dur = int(src_meta["DURATION"])
                if dur > 0:
                    meta["DURATION"] = str(dur)
            except (TypeError, ValueError):
                pass
        meta["ENC_KM"] = str(src_meta["ENC_KM"])
        meta["OID"] = new_oid
        meta["SID"] = expected_sid

        sent = self.c.send_message(to, None, content_type=ct, metadata=meta, require_encrypted=True,
                                   seq=local_id, forward_from=src_id)
        local_meta = {**meta, "e2eeVersion": "2"}
        local_msg = {"from": self.c.mid, "to": to, "contentType": ct, "contentMetadata": local_meta,
                     "relatedMessageId": src_id, "messageRelationType": 0, "relatedMessageServiceCode": 1}
        return {"id": sent.get("id"), "createdTime": sent.get("createdTime"), "flow": FLOW_V2,
                "content_type": ct, "contentMetadata": sent.get("contentMetadata") or {},
                "local_message": local_msg, "name": src_meta.get("FILE_NAME"),
                "notes": ["forwarded via OBS V2 copy.obs + E2EE sendMessage"]}

    def send_android_image(self, to: str, data: bytes, original: bool) -> dict:
        """LINE for Android image (jk8.p1 → kk8.h0.b()): preprocess and make the thumbnail (both
        local, the thumbnail is made for either flow), take the next local message id, then the
        flow x41.a.a(IMAGE, chat) (client.media_message_flow: V1 unless the server configuration
        flag function.media.message.flow.v2.image is "Y" and determineMediaMessageFlow says V2; its
        failure fails the message, no fallback to V1; Square chats are always V1) and upload."""
        self._check_chat(to)
        if not data:
            raise ValueError("file is empty")
        next_id = getattr(self.c, "next_local_message_id", None)
        if next_id is None:
            raise MediaUnsupported("sending an image needs the client's local message id counter "
                                   "(next_local_message_id: the sendMessage seq, chat_history row id), "
                                   "which this client does not provide")
        max_dim, quality = ANDROID_IMAGE_MEDIUM
        body = android_original_image(data, quality) if original else android_standard_image(data, max_dim, quality)
        thumb = android_thumbnail(data)              # jk8.p1: "Failed to save thumbnail image" fails it
        flow_of = getattr(self.c, "media_message_flow", None)
        local_id = int(next_id())
        flow = flow_of(to, CT_IMAGE) if flow_of is not None and not android_is_square(to) else FLOW_V1
        if flow == FLOW_V2:
            return self._send_android_image_v2(to, data, body, thumb, local_id, original)
        return self._send_android_image_v1(to, body, local_id, original, quality)

    def _send_android_image_v1(self, to: str, body: bytes, local_id: int, original: bool, quality: int,
                               group: tuple[str, int, int] | None = None) -> dict:
        """Flow V1 (module docstring): POST /r/{talk|g2}/m/reqseq; the server creates the message.
        `group` = (GID, GTOTAL, GSEQ) of a multi-image upload (X-Talk-Meta / X-Square-Meta)."""
        key, row = self._obs_lookup(ANDROID_OBS_V1_TABLE, body)   # pk8.a0 / pk8.p: qk8.c.b(file)
        name = f"{local_id}.original" if original else str(local_id)
        meta = android_group_meta(*group, square=android_is_square(to)) if group else None
        copied = None
        if row is not None:
            try:
                copied = self._copy_v1(row, to, local_id, meta)
            except _CopyFallback:
                copied = None                        # h51.d.c(): upload instead
        if copied is not None:
            rh, oid = copied, _header_ci(copied, "x-obs-oid")
        else:
            params = android_obs_params(android_v1_image_params(name, to, local_id, quality, original, len(body)))
            rh = self._android_upload(android_v1_upload_path(to), params, android_content_type(name, "IMAGE"),
                                      body, meta=meta).headers
            oid = _header_ci(rh, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid (no message id)")
        if oid:                                      # pk8.y: only a non-empty oid is cached
            self._obs_store(ANDROID_OBS_V1_TABLE, key, {"obs_id": oid,
                                                        "chat_type": 1 if android_is_square(to) else 0})
        return {"id": oid, "flow": 1, "content_type": 1, "name": name, "contentMetadata": {},
                "local_id": local_id, "obs_hash": _header_ci(rh, "x-obs-hash"),
                "gid": _header_ci(rh, "x-line-message-gid"), "copied": copied is not None,
                "notes": [("copied on the server from this account's earlier upload of the same file "
                           "(copy.obs, h51.v)" if copied is not None else
                           "sent like LINE for Android flow V1: the server created the message from the "
                           "upload (no sendMessage, no E2EE)"),
                          "original file with DateTime / SubSec / GPS EXIF tags cleared" if original else
                          "standard quality: max 1280×1280 pixels, JPEG quality 70, no EXIF"]}

    def _send_android_image_v2(self, to: str, source: bytes, body: bytes, thumb: bytes, local_id: int,
                               original: bool, group: tuple[str, int, int] | None = None) -> dict:
        """Flow V2 (pk8.w → h51.u.h() → h51.m.b(), then jk8.p1.j() → kk8.e4 → /S4 sendMessage):
          key       32 random bytes per message (a54.d.f()), shared by main file and preview
          main      POST /r/talk/emi/reqid-<uuid>, body = encrypt_media(file) (+32 B HMAC),
                    x-obs-params {ver 2.0, name, type FILE, range}, content-type "" → x-obs-oid
                    (the app goes on with "" when it is missing; here that stops the send)
          preview   POST /r/talk/emi/<OID>__ud-preview, the thumbnail encrypted with the same key,
                    name "<localId>.thumb", no X-Talk-Meta
          message   seq = local id; contentType IMAGE, hasContent, contentMetadata
                    [PREMIUM_MUTE_MESSAGE] NOTIFICATION_DISABLED "null" (jk8.m1.a(), NONE),
                    [MEDIA_CONTENT_INFO (original)], ENC_KM, OID, SID "emi", FILE_SIZE (plain stored
                    size); E2EE body {"keyMaterial": ENC_KM}, ENC_KM removed, e2eeVersion added (mk8.a).
        Only sent encrypted: when E2EE is off for the account (lh8.c.b()) or the chat's negotiation
        does not allow IMAGE, the app would send the message in plain text with ENC_KM in it; here
        the send stops (before the upload when that is already known)."""
        c = self.c
        self._v2_refusal(to, CT_IMAGE)
        mute_meta = self._android_mute_metadata()
        key, row = self._obs_lookup(ANDROID_OBS_V2_TABLE, body)   # pk8.w / pk8.o: qk8.c.a(file, "emi")
        sid = ANDROID_V2_SID[CT_IMAGE]
        name = f"{local_id}.original" if original else str(local_id)
        oid = None
        if row is not None:
            try:
                oid = self._copy_v2(row, row["server_message_id"])
            except _CopyFallback:
                oid = None                           # h51.d.c(): upload instead
            if oid is not None and not oid:
                raise RuntimeError("copy.obs answered without x-obs-oid: not continued (the app would go on "
                                   "with an empty OID)")
        if oid:
            # h51.h.a(): i51.e.b.a(cached file_size, "emi", new OID, cached key material); no preview
            km, size = row["key_material"], int(row.get("file_size") or 0)
        else:
            km, size = base64.b64encode(os.urandom(32)).decode(), len(body)
            enc = encrypt_media(body, km)
            r = self._android_upload(android_v2_upload_path(sid, android_v2_reqid()),
                                     android_obs_params(android_v2_params(name, len(enc))),
                                     android_content_type(name, "FILE"), enc)
            oid = _header_ci(r.headers, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid: not continued (the app would go on "
                                   "with an empty OID)")
            thumb_name = f"{local_id}.thumb"
            enc_thumb = encrypt_media(thumb, km)
            self._android_upload(android_v2_upload_path(sid, f"{oid}__ud-preview"),
                                 android_obs_params(android_v2_params(thumb_name, len(enc_thumb))),
                                 android_content_type(thumb_name, "FILE"), enc_thumb)
        copied = row is not None and km == row.get("key_material")
        meta: dict = dict(mute_meta)                 # jk8.p1: IS_SEND_ORIGINAL_IMAGE (dropped by e4.k), m1.a()
        if original:
            meta["MEDIA_CONTENT_INFO"] = android_media_content_info(source, len(body))
        meta.update({"ENC_KM": km, "OID": oid, "SID": sid})
        if size > 0:                                 # p1.c.a(): Y(FILE_SIZE) only when > 0
            meta["FILE_SIZE"] = str(size)
        if group:
            # pk8.o.g(): X(GID, str), M(GSEQ, i2), M(GTOTAL, size) after p1.c.a()
            meta.update({"GID": group[0], "GSEQ": str(group[2]), "GTOTAL": str(group[1])})
        sent = c.send_message(to, None, content_type=CT_IMAGE, metadata=meta, require_encrypted=True,
                              seq=local_id)
        if sent.get("id"):
            # pk8.u / pk8.n: after the sendMessage answer (jk8.k1.a), INSERT OR REPLACE the row with the
            # new server message id, the key material used, "emi", the OID and the size
            self._obs_store(ANDROID_OBS_V2_TABLE, key, {"key_material": km, "server_message_id": sent["id"],
                                                        "space_id": sid, "object_id": oid, "file_size": size})
        return {"id": sent.get("id"), "flow": 2, "content_type": 1, "name": name, "local_id": local_id,
                "oid": oid, "createdTime": sent.get("createdTime"), "copied": copied,
                "gid": (sent.get("responseContentMetadata") or {}).get("GID") or None,
                "contentMetadata": {k: v for k, v in (sent.get("contentMetadata") or {}).items() if k != "ENC_KM"},
                "notes": [("copied on the server from this account's earlier upload of the same file "
                           "(copy.obs, h51.h), then an E2EE sendMessage with the earlier key material"
                           if copied else
                           "sent like LINE for Android flow V2: encrypted upload to OBS (emi), preview "
                           "(__ud-preview), then an E2EE sendMessage carrying the key material"),
                          "original file with DateTime / SubSec / GPS EXIF tags cleared" if original else
                          "standard quality: max 1280×1280 pixels, JPEG quality 70, no EXIF"]}

    def send_android_images(self, to: str, items: list[bytes], original: bool) -> list[dict]:
        """Several images picked together (j1.o MultipleImage → jk8.p1 → kk8.h0.b() d.a): every image
        gets its local id and is preprocessed, one flow x41.a.a(IMAGE, chat) for the group, then:
          V1 pk8.p.run()  one upload after the other; the first with X-Talk-Meta {GID "0", GTOTAL n,
                          GSEQ 1}; its answer's x-line-message-gid is the group id (none → the rest
                          fails, nothing more is uploaded); image k with {GID gid, GTOTAL n, GSEQ k}.
          V2 pk8.o.run()  per image: encrypted upload + preview, then sendMessage with GID / GSEQ /
                          GTOTAL in contentMetadata (GID "0" for the first; then the GID of the
                          first sendMessage's answer, "" when missing — an empty value is dropped);
                          a failed send stops the rest.
        A failure raises; images sent before it stay sent (as in the app)."""
        self._check_chat(to)
        if len(items) < 2:
            raise ValueError("an image group needs at least two images")
        if any(not d for d in items):
            raise ValueError("file is empty")
        next_id = getattr(self.c, "next_local_message_id", None)
        if next_id is None:
            raise MediaUnsupported("sending images needs the client's local message id counter")
        max_dim, quality = ANDROID_IMAGE_MEDIUM
        prepared = []
        for data in items:
            body = android_original_image(data, quality) if original else android_standard_image(data, max_dim, quality)
            prepared.append((data, body, android_thumbnail(data)))
        ids = [int(next_id()) for _ in prepared]
        flow_of = getattr(self.c, "media_message_flow", None)
        flow = flow_of(to, CT_IMAGE) if flow_of is not None and not android_is_square(to) else FLOW_V1
        n, out, gid = len(prepared), [], "0"
        for k, ((data, body, thumb), local_id) in enumerate(zip(prepared, ids), start=1):
            group = (gid, n, k)
            if flow == FLOW_V2:
                res = self._send_android_image_v2(to, data, body, thumb, local_id, original, group=group)
                if k == 1:
                    gid = res.get("gid") or ""
            else:
                res = self._send_android_image_v1(to, body, local_id, original, quality, group=group)
                if k == 1:
                    if not res.get("gid"):
                        out.append(res)
                        raise RuntimeError("the first image of the group was answered without x-line-message-gid: "
                                           "LINE for Android fails the other images (pk8.p.run()); "
                                           f"sent: {[r['id'] for r in out]}")
                    gid = res["gid"]
            out.append(res)
        return out

    def send_android_voice(self, to: str, data: bytes) -> dict:
        """An MP4 / M4A audio file shared to LINE (intent type audio/* → j1.a with voice_duration 0)
        as a voice message (jk8.p1 j1.a → kk8.h0.b() d.b):
          duration  MediaPlayer.getDuration() (jk8.p1.a.a(), mp4_audio_info) → DURATION metadata
          stored    "voice_<localId>.aac" (s41.i.a(AUDIO)): lr8.a qt-faststart of the file
                    (qt_faststart), or the file unchanged when that returns false / fails
          flow      x41.a.a(AUDIO, chat); Square chats V1
          V1        pk8.c → h51.b.i(): POST /r/{talk|g2}/m/reqseq, params {ver 1.0, name, type
                    AUDIO, tomid, duration, oid reqseq, reqseq, range}, content-type
                    MimeTypeMap("aac") = audio/aac; the server creates the message
          V2        pk8.b → h51.m(AUDIO).b(): POST /r/talk/ema/reqid-<uuid> (no preview, no hash),
                    then sendMessage AUDIO (seq = local id) with DURATION, ENC_KM, OID, SID "ema",
                    FILE_SIZE; E2EE body {"keyMaterial"}."""
        self._check_chat(to)
        info = mp4_audio_info(data)
        if info is None:
            raise MediaUnsupported("only MP4 / M4A audio files (sound tracks only, not fragmented) are sent as "
                                   "voice messages: their duration is computed as Android's MediaPlayer reads it")
        next_id = getattr(self.c, "next_local_message_id", None)
        flow_of = getattr(self.c, "media_message_flow", None)
        if next_id is None or flow_of is None:
            raise MediaUnsupported("sending a voice message needs the client's local message id counter and media flow")
        duration = int(info["duration_ms"])
        stored = qt_faststart(data) or data
        local_id = int(next_id())
        name = f"voice_{local_id}.aac"
        flow = FLOW_V1 if android_is_square(to) else flow_of(to, CT_AUDIO)
        if flow != FLOW_V2:
            params = android_obs_params(android_v1_audio_params(name, to, local_id, duration, len(stored)))
            r = self._android_upload(android_v1_upload_path(to), params, android_content_type(name, "AUDIO"), stored)
            oid = _header_ci(r.headers, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid (no message id)")
            return {"id": oid, "flow": 1, "content_type": CT_AUDIO, "name": name, "local_id": local_id,
                    "duration_ms": duration, "contentMetadata": {"DURATION": str(duration)},
                    "obs_hash": _header_ci(r.headers, "x-obs-hash"),
                    "notes": ["sent like LINE for Android flow V1 (voice message): the server created the "
                              "message from the upload"]}
        self._v2_refusal(to, CT_AUDIO)
        sid = ANDROID_V2_SID[CT_AUDIO]
        km = base64.b64encode(os.urandom(32)).decode()
        enc = encrypt_media(stored, km)
        r = self._android_upload(android_v2_upload_path(sid, android_v2_reqid()),
                                 android_obs_params(android_v2_params(name, len(enc))),
                                 android_content_type(name, "FILE"), enc)
        oid = _header_ci(r.headers, "x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload answered without x-obs-oid: not continued (the app would go on "
                               "with an empty OID)")
        meta = {"DURATION": str(duration), "ENC_KM": km, "OID": oid, "SID": sid, "FILE_SIZE": str(len(stored))}
        sent = self.c.send_message(to, None, content_type=CT_AUDIO, metadata=meta, require_encrypted=True,
                                   seq=local_id)
        return {"id": sent.get("id"), "flow": 2, "content_type": CT_AUDIO, "name": name, "local_id": local_id,
                "oid": oid, "duration_ms": duration, "createdTime": sent.get("createdTime"),
                "contentMetadata": {k: v for k, v in (sent.get("contentMetadata") or {}).items() if k != "ENC_KM"},
                "notes": ["sent like LINE for Android flow V2 (voice message): encrypted upload to OBS (ema), "
                          "then an E2EE sendMessage"]}

    def send_android_video(self, to: str, data: bytes) -> dict:
        """LINE for Android video message (AUDIT_MEDIA_SEND §12, §13):
          flow      x41.a.a(VIDEO, chat); Square chats V1. V2 → _send_android_video_v2, only when
                    LINE_ANDROID_DENSITY_DPI is set (the preview size depends on it), otherwise
                    refused (ANDROID_VIDEO_V2_OFF)
          copy      qk8.c.b(original file) hit in message_content_obs_id_cache → h51.v copy.obs with
                    dst params {reqseq, oid, tomid, type "video", duration}; fallback rules as images
          transcode h51.f0.a() → f87.l.g() targets (android_video_policy / _target_size /
                    _ffmpeg_args; ffmpeg stands in for MediaCodec), lr8.a qt_faststart; a result over
                    209715200 bytes fails the message (refused here, nothing uploaded)
          V1        pk8.i0 → h51.f0.i → h51.z: POST /r/{talk|g2}/m/reqseq, name "<UUID>.mp4", params
                    {ver, name, type VIDEO, tomid, duration (original, ms), oid reqseq, reqseq, range},
                    content-type video/mp4, no preview; the server creates the message (x-obs-oid).
        No duration limit is applied (none found in the APK)."""
        import uuid
        c = self.c
        self._check_chat(to)
        if not data:
            raise ValueError("file is empty")
        next_id = getattr(c, "next_local_message_id", None)
        flow_of = getattr(c, "media_message_flow", None)
        if next_id is None or flow_of is None:
            raise MediaUnsupported("sending a video needs the client's local message id counter and media flow")
        flow = FLOW_V1 if android_is_square(to) else flow_of(to, CT_VIDEO)
        if flow == FLOW_V2:
            dpi = android_density_dpi()
            if dpi is None:
                raise MediaUnsupported(ANDROID_VIDEO_V2_OFF)
            self._v2_refusal(to, CT_VIDEO)
        tools = android_video_tools()
        info = android_probe_video(data, tools)
        policy_of = getattr(c, "video_transcoding_policy", None)
        policy = android_video_policy(policy_of() if policy_of is not None else None)
        duration = info.get("duration_ms")
        if flow == FLOW_V2:
            return self._send_android_video_v2(to, data, info, policy, tools, dpi)
        local_id = int(next_id())
        key, row = self._obs_lookup(ANDROID_OBS_V1_TABLE, data)      # pk8.i0: qk8.c.b(original)
        copied = None
        if row is not None:
            try:
                copied = self._copy_v1(row, to, local_id, None, "video",
                                       [("duration", str(duration))] if duration is not None else None)
            except _CopyFallback:
                copied = None                                        # h51.d.c(): upload instead
        name, stored, args = None, None, None
        if copied is not None:
            rh, oid = copied, _header_ci(copied, "x-obs-oid")
        else:
            out = android_transcode_video(data, info, policy, tools)
            stored, args = out["data"], out["args"]
            if len(stored) > ANDROID_VIDEO_MAX_BYTES:
                raise MediaUnsupported(f"the transcoded video is {len(stored)} bytes, over LINE for Android's "
                                       f"{ANDROID_VIDEO_MAX_BYTES}-byte limit: the app fails the message")
            name = f"{uuid.uuid4()}.mp4"                             # h51.z: UUID.randomUUID() + ".mp4"
            params = android_obs_params(android_v1_video_params(name, to, local_id, duration, len(stored)))
            rh = self._android_upload(android_v1_upload_path(to), params, android_content_type(name, "VIDEO"),
                                      stored).headers
            oid = _header_ci(rh, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid (no message id)")
        if oid:                                                      # pk8.y: only a non-empty oid is cached
            self._obs_store(ANDROID_OBS_V1_TABLE, key, {"obs_id": oid,
                                                        "chat_type": 1 if android_is_square(to) else 0})
        return {"id": oid, "flow": 1, "content_type": CT_VIDEO, "name": name, "local_id": local_id,
                "duration_ms": duration, "copied": copied is not None, "size": len(stored) if stored else None,
                "ffmpeg_args": args, "contentMetadata": {"DURATION": str(duration)} if duration is not None else {},
                "obs_hash": _header_ci(rh, "x-obs-hash"),
                "notes": [("copied on the server from this account's earlier upload of the same video "
                           "(copy.obs, h51.v)" if copied is not None else
                           "sent like LINE for Android flow V1: re-encoded to the app's transcoding targets "
                           "(ffmpeg standing in for MediaCodec), then uploaded; the server created the message"),
                          "no duration limit applied (none found in LINE for Android)"]}

    def _send_android_video_v2(self, to: str, data: bytes, info: dict, policy: dict, tools, dpi: int) -> dict:
        """Flow V2 (pk8.e0 → h51.f0 (h51.d.c) → h51.m(VIDEO).b(), then kk8.e4 sendMessage):
          thumb     s41.g.g(c, q41.d.c(original uri), null): frame scaled to fit px × px, px =
                    getDimensionPixelSize(240dp) at LINE_ANDROID_DENSITY_DPI; white canvas, JPEG 80,
                    "<localId>.thumb" (no thumbnail → the app fails the message, i51.e.a.g)
          copy      qk8.c.a(original, "emv") in message_content_encryption_cache → h51.h copy.obs (sid
                    emv); i51.e.b.a(cached file_size, "emv", new OID, cached key); no upload
          transcode as V1 (h51.f0.a()); > 209715200 bytes fails the message
          main      POST /r/talk/emv/reqid-<uuid>, name "<UUID>.mp4", encrypt_media(is_video=True)
                    (HMAC over the 128 KiB ciphertext chunk hashes)
          preview   POST /r/talk/emv/<OID>__ud-preview, the thumb encrypted with the same key
          hash      POST /r/talk/emv/<OID>__ud-hash, plain body = the chunk hashes, params a("hash")
          message   contentType VIDEO; DURATION, m1.a mute entries, ENC_KM, OID, SID "emv", FILE_SIZE
                    (transcoded size); E2EE body {"keyMaterial"}."""
        import uuid
        c = self.c
        mute_meta = self._android_mute_metadata()
        duration = info.get("duration_ms")
        local_id = int(c.next_local_message_id())
        px = android_dimension_px(ANDROID_VIDEO_THUMB_DP, dpi)
        thumb = android_video_thumbnail(android_video_frame(data, duration, tools), px)
        sid = ANDROID_V2_SID[CT_VIDEO]
        key, row = self._obs_lookup(ANDROID_OBS_V2_TABLE, data, sid)   # pk8.e0: qk8.c.a(original, "emv")
        oid, name, args = None, None, None
        if row is not None:
            try:
                oid = self._copy_v2(row, row["server_message_id"], sid)
            except _CopyFallback:
                oid = None                                           # h51.d.c(): upload instead
            if oid is not None and not oid:
                raise RuntimeError("copy.obs answered without x-obs-oid: not continued (the app would go on "
                                   "with an empty OID)")
        if oid:
            km, size = row["key_material"], int(row.get("file_size") or 0)
        else:
            out = android_transcode_video(data, info, policy, tools)
            stored, args = out["data"], out["args"]
            if len(stored) > ANDROID_VIDEO_MAX_BYTES:
                raise MediaUnsupported(f"the transcoded video is {len(stored)} bytes, over LINE for Android's "
                                       f"{ANDROID_VIDEO_MAX_BYTES}-byte limit: the app fails the message")
            km, size = base64.b64encode(os.urandom(32)).decode(), len(stored)
            name = f"{uuid.uuid4()}.mp4"                             # h51.f0.h: UUID + ".mp4"
            enc = encrypt_media(stored, km, is_video=True)
            r = self._android_upload(android_v2_upload_path(sid, android_v2_reqid()),
                                     android_obs_params(android_v2_params(name, len(enc))),
                                     android_content_type(name, "FILE"), enc)
            oid = _header_ci(r.headers, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid: not continued (the app would go on "
                                   "with an empty OID)")
            thumb_name = f"{local_id}.thumb"
            enc_thumb = encrypt_media(thumb, km)
            self._android_upload(android_v2_upload_path(sid, f"{oid}__ud-preview"),
                                 android_obs_params(android_v2_params(thumb_name, len(enc_thumb))),
                                 android_content_type(thumb_name, "FILE"), enc_thumb)
            hashes_ = android_chunk_hashes(enc)
            hash_args = (android_v2_upload_path(sid, f"{oid}__ud-hash"),
                         android_obs_params(android_v2_params("hash", len(hashes_))),
                         android_content_type("hash", "FILE"), hashes_)
            try:
                self._android_upload(*hash_args)
            except RuntimeError:
                self._android_upload(*hash_args)                     # h51.m.b(): one retry on l44.h
        copied = row is not None and km == row.get("key_material")
        meta: dict = {}
        if duration is not None:
            meta["DURATION"] = str(duration)                         # eh8.b.U
        meta.update(mute_meta)
        meta.update({"ENC_KM": km, "OID": oid, "SID": sid})
        if size > 0:
            meta["FILE_SIZE"] = str(size)
        sent = c.send_message(to, None, content_type=CT_VIDEO, metadata=meta, require_encrypted=True,
                              seq=local_id)
        if sent.get("id"):
            self._obs_store(ANDROID_OBS_V2_TABLE, key, {"key_material": km, "server_message_id": sent["id"],
                                                        "space_id": sid, "object_id": oid, "file_size": size})
        return {"id": sent.get("id"), "flow": 2, "content_type": CT_VIDEO, "name": name, "local_id": local_id,
                "oid": oid, "createdTime": sent.get("createdTime"), "copied": copied, "duration_ms": duration,
                "size": size, "ffmpeg_args": args, "preview_px": px, "density_dpi": dpi,
                "contentMetadata": {k: v for k, v in (sent.get("contentMetadata") or {}).items() if k != "ENC_KM"},
                "notes": [("copied on the server from this account's earlier upload of the same video "
                           "(copy.obs, h51.h), then an E2EE sendMessage with the earlier key material"
                           if copied else
                           "sent like LINE for Android flow V2: re-encoded (ffmpeg standing in for MediaCodec), "
                           "encrypted upload to OBS (emv), preview (__ud-preview), chunk hashes (__ud-hash), "
                           "then an E2EE sendMessage carrying the key material"),
                          f"preview fitted to {px}×{px} px (240dp at {ANDROID_DENSITY_ENV}={dpi})",
                          "no duration limit applied (none found in LINE for Android)"]}

    def _v2_refusal(self, to: str, content_type: int) -> None:
        c = self.c
        refusal = c.v2_media_refusal(to, content_type) if hasattr(c, "v2_media_refusal") else \
            "this client cannot encrypt the flow V2 message"
        if refusal:
            raise MediaUnsupported(f"LINE for Android chose flow V2 (E2EE OBS) for this chat, but {refusal}; "
                                   "the app would then send the message unencrypted with its key material "
                                   "(ENC_KM) in plain text, so nothing is sent")

    def _android_mute_metadata(self) -> dict:
        """jk8.m1.a(bVar, ne8.f.NONE) entries of an image message (AndroidClient.send_mute_metadata)."""
        fn = getattr(self.c, "send_mute_metadata", None)
        if fn is None:
            raise MediaUnsupported("this client cannot tell the image message's NOTIFICATION_DISABLED / "
                                   "PREMIUM_MUTE_MESSAGE entries (jk8.m1.a() needs the server configuration)")
        return dict(fn())

    def send_android_file(self, to: str, data: bytes, name: str) -> dict:
        """LINE for Android file (module doc, ANDROID FILE): whitelist, local id, flow
        x41.a.a(VIDEO, chat), then flow V2 (encrypted upload to /r/talk/emf/…, E2EE sendMessage);
        flow V1: the plain upload (server-created message)."""
        c = self.c
        self._check_chat(to)
        if not data:
            raise ValueError("file is empty")                       # h51.d.c(): file.length() <= 0 fails
        if len(data) > ANDROID_FILE_MAX_BYTES:
            raise ValueError("file is larger than 1 GB (LINE for Android: \"The file is larger than 1GB.\")")
        name = os.path.basename(name or "")
        if not name:
            raise ValueError("a file name is needed (FILE_NAME)")
        whitelist_of = getattr(c, "file_extension_whitelist", None)
        if whitelist_of is None:
            raise MediaUnsupported("this client has no getConfigurations whitelist "
                                   "(function.file.extension.whitelist), which the app checks first")
        whitelist = whitelist_of()
        if not android_file_whitelist_allows(name, whitelist, square=android_is_square(to)):
            ext = android_file_extension(name)
            raise MediaUnsupported(f"LINE for Android does not send files with the extension \"{ext}\": it is not "
                                   "in the server configuration function.file.extension.whitelist "
                                   f"({whitelist!r}; jk8.p1 → w41.a)")
        next_id = getattr(c, "next_local_message_id", None)
        flow_of = getattr(c, "media_message_flow", None)
        if next_id is None or flow_of is None:
            raise MediaUnsupported("sending a file needs the client's local message id counter and media flow")
        local_id = int(next_id())                                   # jk8.p1: zVar.b() inserts the row
        # kk8.h0.b(): d.c asks i51.b.VIDEO; x41.a.a(): Square chats are always V1
        flow = FLOW_V1 if android_is_square(to) else flow_of(to, CT_VIDEO)
        if flow != FLOW_V2:
            # pk8.f → h51.r(V1).i(): POST /r/talk/m/reqseq with the original name; the server creates
            # the FILE message from the upload (FILE_NAME = params name), x-obs-oid is its id
            params = android_obs_params(android_v1_file_params(name, to, local_id, len(data)))
            r = self._android_upload(android_v1_upload_path(to), params, android_content_type(name, "FILE"), data)
            oid = _header_ci(r.headers, "x-obs-oid")
            if not oid:
                raise RuntimeError("OBS upload answered without x-obs-oid (no message id)")
            return {"id": oid, "flow": 1, "content_type": CT_FILE, "name": name, "local_id": local_id,
                    "contentMetadata": {"FILE_NAME": name, "FILE_SIZE": str(len(data))},
                    "obs_hash": _header_ci(r.headers, "x-obs-hash"),
                    "notes": ["sent like LINE for Android flow V1: the server created the FILE message from the "
                              "upload (no sendMessage, no E2EE)", "the file's bytes are sent unchanged"]}
        self._v2_refusal(to, CT_FILE)
        sid = ANDROID_V2_SID[CT_FILE]
        km = base64.b64encode(os.urandom(32)).decode()
        stored = str(local_id)                                      # s41.i.a(): FILE → "<localId>"
        enc = encrypt_media(data, km)                               # no chunk hasher (VIDEO only)
        r = self._android_upload(android_v2_upload_path(sid, android_v2_reqid()),
                                 android_obs_params(android_v2_params(stored, len(enc))),
                                 android_content_type(stored, "FILE"), enc)
        oid = _header_ci(r.headers, "x-obs-oid")
        if not oid:
            raise RuntimeError("OBS upload answered without x-obs-oid: not continued (the app would go on "
                               "with an empty OID)")
        meta = {"FILE_NAME": name, "FILE_SIZE": str(len(data)), "ENC_KM": km, "OID": oid, "SID": sid}
        sent = c.send_message(to, None, content_type=CT_FILE, metadata=meta, require_encrypted=True,
                              seq=local_id)
        return {"id": sent.get("id"), "flow": 2, "content_type": CT_FILE, "name": name, "local_id": local_id,
                "oid": oid, "createdTime": sent.get("createdTime"),
                "contentMetadata": {k: v for k, v in (sent.get("contentMetadata") or {}).items() if k != "ENC_KM"},
                "notes": ["sent like LINE for Android flow V2: encrypted upload to OBS (emf), then an E2EE "
                          "sendMessage carrying the key material and the file name",
                          "the file's bytes are sent unchanged"]}


# ── Mac flow 1 file upload: request pieces (AUDIT_MAC_MEDIA §5) ──

MAC_LEGACY_UPLOAD_PATH = "/r/talk/m/reqseq"        # 0x10201273c with svc talk, sid "m", oid "reqseq"
MAC_SQUARE_UPLOAD_PATH = "/r/g2/m/reqseq"          # uploadContent svc 0x101d29f5c: toType Square (0x101ce7818) → "g2"
MAC_BOUNDARY = "------b122508--"                   # 0x1059b86ff
MAC_FILE_MAX_BYTES = 209715200                     # MediaCheck opts +0x08 / +0x20 (200 MB)
# extension → MIME (0x1005bc4f8, table 0x105d65088, 73 entries; anything else application/octet-stream)
MAC_MIME = dict(x.split("=", 1) for x in (
    ".txt=text/plain .sln=text/plain .bat=text/plain .inc=text/plain .pyc=text/plain .dpr=text/plain "
    ".vbg=text/plain .vbp=text/plain .vbr=text/plain .vbs=text/plain .asm=text/plain .asp=text/plain "
    ".aspx=text/plain .java=text/plain .xaml=text/plain .cs=text/plain .cc=text/plain .cxx=text/plain "
    ".vcproj=text/plain .ini=text/plain .make=text/plain .pm=text/plain .cgi=text/plain .php=text/plain "
    ".log=text/plain .lod=text/plain .h=text/plain .hpp=text/plain .cpp=text/plain .c=text/plain .m=text/plain "
    ".mm=text/plain .xml=text/xml .xsl=text/xml .xsd=text/xml .html=text/html .htm=text/html "
    ".js=text/javascript .vb=text/plain .rb=text/plain .sh=text/plain .mov=video/quicktime .qt=video/quicktime "
    ".mpg=video/mpeg .mpe=video/mpeg .mpeg=video/mpeg .mp3=video/mpeg .mp4=video/mp4 .avi=video/mp4 "
    ".ogg=video/xmsvideo "
    ".pptx=application/vnd.openxmlformats-officedocument.presentationml.presentation "
    ".pptm=application/vnd.openxmlformats-officedocument.presentationml.presentation "
    ".ppt=application/mspowerpoint "
    ".xlsx=application/vnd.openxmlformats-officedocument.spreadsheetml.sheet "
    ".xlsm=application/vnd.openxmlformats-officedocument.spreadsheetml.sheet .xls=application/vnd.ms-excel "
    ".docx=application/vnd.openxmlformats-officedocument.wordprocessingml.document "
    ".docm=application/vnd.openxmlformats-officedocument.wordprocessingml.document .doc=application/msword "
    ".xul=application/vnd.mozilla.xul+xml .swf=application/x-shockwave-flash .css=text/css .gif=image/gif "
    ".jpg=image/jpeg .jpeg=image/jpeg .png=image/png .tiff=image/tiff .ico=image/vnd.microsoft.icon "
    ".zip=application/zip .pdf=application/pdf .csv=text/csv .m4a=audio/x-m4a .aac=audio/aac").split())
def mac_mime(name: str) -> str:
    """0x1005bc4f8 on the extension of the file path (lower-cased, "." prefixed)."""
    return MAC_MIME.get(os.path.splitext(name)[1].lower(), "application/octet-stream")


def mac_upload_name(name: str) -> str:
    """The params "name" and the multipart filename: the file's basename, CFStringNormalize form C
    (0x101321a34 → 0x101321ab0, x1 = 2) into a 2048-byte buffer. JSON escaping: mac_json_string."""
    import unicodedata
    base = os.path.basename((name or "").replace("\\", "/"))
    base = unicodedata.normalize("NFC", base)
    if not base or base in (".", ".."):
        raise ValueError("the file needs a name")
    if any((ord(ch) < 0x20 and ch not in "\b\f\n\r\t") or ord(ch) == 0x7F for ch in base):
        raise MediaUnsupported("file names with control characters are not sent (how the app's JSON writer "
                               "escapes them, 0x1013ced14 → \\u…, was not traced to the digit case)")
    if len(base.encode("utf-8")) >= 2048:
        raise ValueError("file name too long")
    return base


def mac_json_string(v: str) -> str:
    """CommLib's JSON string writer (0x1013ce928): if the value has none of " \\ \\b \\f \\n \\r \\t
    it is written as is between quotes (no "/" escaping, UTF-8 as is); otherwise those become
    \\" \\\\ \\b \\f \\n \\r \\t (0x1013cea44..0x1013ceabc)."""
    table = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return '"' + "".join(table.get(ch, ch) for ch in v) + '"'


def mac_file_params_json(name: str, reqseq: int, tomid: str) -> str:
    """0x10202970c for a flow-1 FILE task (vt+0x1f8 0x10201f230: params reqseq, tomid, oid "", no
    original, no audlen / duration): an insertion-ordered DataSet, all values strings."""
    entries = [("type", "file"), ("ver", "2.0"), ("name", name), ("oid", "reqseq"),
               ("reqseq", str(int(reqseq))), ("tomid", tomid)]
    return "{" + ",".join(mac_json_string(k) + ":" + mac_json_string(v) for k, v in entries) + "}"


def mac_multipart(params_json: str, filename: str, data: bytes) -> tuple[bytes, str]:
    """HttpParameterBuilder::buildMultipartParameter (0x10121cac0): each part "--" + boundary +
    CRLF; params (kind 0): Content-Disposition name="params", CRLF CRLF, value, CRLF; file
    (kind 1, a path): Content-Disposition name="file"; filename="<basename>", CRLF,
    "Content-Type: <mime>", CRLF CRLF, the bytes, CRLF (0x10121d3f0); then "--" + boundary +
    "--" CRLF. Content-Type multipart/form-data; boundary=------b122508--."""
    crlf = b"\r\n"
    b = ("--" + MAC_BOUNDARY).encode()
    body = (b + crlf + b'Content-Disposition: form-data; name="params"' + crlf + crlf
            + params_json.encode("utf-8") + crlf
            + b + crlf + ('Content-Disposition: form-data; name="file"; filename="%s"' % filename).encode("utf-8")
            + crlf + ("Content-Type: " + mac_mime(filename)).encode() + crlf + crlf
            + data + crlf + b + b"--" + crlf)
    return body, "multipart/form-data; boundary=" + MAC_BOUNDARY


# ── Mac image send (AUDIT_MAC_MEDIA §7) ──

# CommLib image magic table 0x1057e9e6c (0x10132e524, only when more than 32 bytes were read)
MAC_IMAGE_MAGIC = ((b"BM", 1), (b"\x89PNG\r\n\x1a\n", 3), (b"GIF", 4), (b"\xff\xd8", 2))
MAC_IMAGE_BMP, MAC_IMAGE_JPEG, MAC_IMAGE_PNG, MAC_IMAGE_GIF = 1, 2, 3, 4
# MediaCheck options (FileChatMessageSendItem ctor 0x100c9a8d4, table 0x103bdc840) with the
# chat_image_quality default 0 → flags 0x1c0 (0x10028ba74)
MAC_IMAGE_SIZE_LIMIT = 0x1400000          # opts+0x10, 20 MB: larger images go as FILE
MAC_IMAGE_MAX_PIXELS = 100_000_000        # opts+0x38 (bit 6): w*h at or above → FILE
MAC_ANIMATED_MAX_PIXELS = 0x400000        # 0x100289578: animated w*h above → FILE
MAC_ANIMATED_MAX_FRAMES = 0x1f5           # 0x100289580: 501 frames or more → FILE
MAC_EXIF_READ = 0x10000                   # removeDateTimeExif / removeGPSExif read 64 KiB
_MAC_JPEG_MARKERS = {0xFFFE, 0xFFE1, 0xFFE0, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE5, 0xFFE6, 0xFFE7, 0xFFE8,
                     0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC, 0xFFED, 0xFFEE, 0xFFEF, 0xFFC0, 0xFFC1, 0xFFC2,
                     0xFFDA, 0xFFDD, 0xFFDB, 0xFFC4}          # table 0x1057e9344


def _mac_open(data: bytes):
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


def mac_image_format(data: bytes) -> int:
    """0x1005eb6d0: QImageReader(path).canRead() and the CommLib magic sniff (0x1005e8e54: the
    first 200 bytes, more than 32 needed) → 1 BMP, 2 JPEG, 3 PNG, 4 GIF; 0 = not an image.
    canRead is approximated with Pillow opening the data."""
    head = data[:200]
    if len(head) <= 32:
        return 0
    fmt = next((t for magic, t in MAC_IMAGE_MAGIC if head.startswith(magic)), 0)
    if not fmt:
        return 0
    try:
        _mac_open(data)
    except Exception:
        return 0
    return fmt


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class _MacExif:
    """The CommLib JPEG EXIF reader as the two removers use it (readJpegMetaData 0x10132e870,
    0x10132ef94): segment walk from offset 2 over the 24 known markers, the last APP1 whose first
    four payload bytes read "EXIF" case-insensitively and whose header is FF E1, len, "Exif\\0\\0";
    TIFF header at APP1 + 10 (+0x90), "MM" → big endian (+0x98), IFD0 assumed at TIFF + 8,
    GPS IFD offset = IFD0 tag 0x8825 (+0x8c)."""

    def __init__(self, buf: bytes):
        self.buf, self.n = buf, len(buf)
        self.app1 = None
        pos = 2
        while self.n > pos + 4:
            marker = struct.unpack_from(">H", buf, pos)[0]
            if marker not in _MAC_JPEG_MARKERS:
                break
            seg = struct.unpack_from(">H", buf, pos + 2)[0]
            if not self.n > pos + 4 + seg:
                break
            if marker == 0xFFE1 and buf[pos + 4:pos + 8].upper() == b"EXIF" and buf[pos + 4:pos + 10] == b"Exif\0\0":
                self.app1 = pos
            pos += 2 + seg
        if self.app1 is None:
            return
        self.base = self.app1 + 10
        self.be = buf[self.base:self.base + 2] == b"MM"
        e = ">" if self.be else "<"
        self.e = e
        if self.base + 10 > self.n or self.u32(self.base + 4) != 8:
            raise MediaUnsupported("JPEG EXIF whose IFD0 is not at offset 8: LINE for Mac's EXIF remover "
                                   "(0x10132d448) assumes it is, so what it writes is not predictable; not sent")
        count = self.u16(self.base + 8)
        cur = self.base + 10
        self.gps = 0
        for _ in range(count):
            if cur + 12 > self.n:
                raise MediaUnsupported("JPEG EXIF IFD0 runs past the first 64 KiB the app reads; not sent")
            if self.u16(cur) == _GPS_IFD_POINTER:
                self.gps = _s32(self.u32(cur + 8))
            cur += 12

    def u16(self, o):
        return struct.unpack_from(self.e + "H", self.buf, o)[0]

    def u32(self, o):
        return struct.unpack_from(self.e + "I", self.buf, o)[0]


def _cstrlen(buf: bytes, pos: int) -> int:
    end = buf.find(b"\0", pos)
    if end < 0:
        raise MediaUnsupported("EXIF date value without a terminating NUL in the first 64 KiB; not sent")
    return end - pos


def mac_remove_private_exif(data: bytes) -> bytes:
    """MetaDataReader::removePrivateExif (0x10132d324) on the copied JPEG: removeDateTimeExif
    (0x10132d448) then removeGPSExif (0x10132dbcc), each on the first 64 KiB read anew ("r+b"),
    only when more than 1024 bytes were read and an EXIF APP1 was found. GIF / PNG / BMP: the
    readers (0x10132e718 / e610 / ee1c) never set the TIFF offset, so nothing is changed.

    removeDateTimeExif: IFD0 entries (from TIFF + 8): value offset < 0 ends the walk; if
    read size > TIFF + offset (32-bit signed): tag 0x0132 → strlen(value) bytes are written at
    that position, 0x8769 → the Exif IFD offset. Then the Exif IFD (TIFF + that offset, TIFF + 0
    when there is none), each entry only while read size >= cursor + 10: 0x9003 / 0x9004 → the same
    write when read size >= the position. The app writes the bytes that follow a zero bool on its
    stack (sp+0x117): 0, the Exif IFD offset so far (u32), the IFD's entry count (u32), the
    64 KiB buffer's address (8 bytes, differs per run: written as zeros here), the cursor (u32),
    the TIFF offset (u32), then function pointers (zeros here).
    removeGPSExif: GPS IFD (TIFF + IFD0 0x8825 value, only when > 0); per entry, when read size >
    TIFF + value (32-bit signed): tag 1 / 3 → 2 zero bytes over the inline value, 2 / 4 → 24 zero
    bytes at TIFF + value, 5 → 1 zero byte inline, 6 → 8 zero bytes at TIFF + value."""
    buf = bytearray(data)
    head = bytes(buf[:MAC_EXIF_READ])
    if len(head) <= 0x400 or not head.startswith(b"\xff\xd8"):
        return data
    x = _MacExif(head)
    if x.app1 is None:
        return data
    n, base = x.n, x.base

    def put(pos, blob):
        buf[pos:pos + len(blob)] = blob

    def filler(length, exif_off, count, cur):
        stack = (b"\0" + struct.pack("<iI", exif_off, count) + bytes(8)
                 + struct.pack("<ii", cur, base) + bytes(64))
        return stack[:length]

    cur = base + 8
    count = x.u16(cur)
    cur += 2
    exif_off = 0
    for _ in range(count):
        ent = cur
        cur += 8
        if cur + 4 > n:
            raise MediaUnsupported("JPEG EXIF IFD0 runs past the first 64 KiB the app reads; not sent")
        off = _s32(x.u32(cur))
        if off < 0:
            break
        pos = _s32(base + off)
        if n > pos:
            tag = x.u16(ent)
            if tag == 0x0132:
                put(pos, filler(_cstrlen(head, pos), exif_off, count, cur))
            elif tag == _EXIF_IFD_POINTER:
                exif_off = _s32(x.u32(cur))
        cur += 4
    cur = base + exif_off
    if cur + 2 > n:
        raise MediaUnsupported("JPEG Exif IFD outside the first 64 KiB the app reads; not sent")
    ecount = x.u16(cur)
    cur += 2
    for _ in range(ecount):
        if not n >= cur + 10:
            break
        ent = cur
        cur += 8
        if cur + 4 > n:
            break
        off = _s32(x.u32(cur))
        if off < 0:
            break
        pos = base + off
        tag = x.u16(ent)
        if tag in (0x9003, 0x9004) and n >= pos:
            put(pos, filler(_cstrlen(head, pos), exif_off, ecount, cur))
        cur += 4

    head = bytes(buf[:MAC_EXIF_READ])                  # removeGPSExif reads the file again
    x = _MacExif(head)
    if x.app1 is None or x.gps <= 0:
        return bytes(buf)
    g = _s32(x.base + x.gps)
    if g + 2 > n:
        raise MediaUnsupported("JPEG GPS IFD outside the first 64 KiB the app reads; not sent")
    gcount = x.u16(g)
    rel = 2
    for _ in range(gcount):
        ent = g + rel
        rel += 8
        if g + rel + 4 > n:
            raise MediaUnsupported("JPEG GPS IFD runs past the first 64 KiB the app reads; not sent")
        off = _s32(x.u32(g + rel))
        pos = _s32(x.base + off)
        if n > pos:
            tag = x.u16(ent)
            inline = g + rel
            if tag in (1, 3):
                put(inline, bytes(2))
            elif tag in (2, 4):
                put(pos, bytes(24))
            elif tag == 5:
                put(inline, bytes(1))
            elif tag == 6:
                put(pos, bytes(8))
        rel += 4
    return bytes(buf[:len(data)])


def mac_image_plan(data: bytes, name: str) -> dict:
    """MediaCheck (0x10028703c) → image check 0x10028913c with chat_image_quality 0 (the default;
    flags 0x1c0). Returns {"kind": "image" | "file", ...}:
      size > 20 MB (opts+0x10)                → FILE (kind 5, 0x1002892b8)
      frame count > 1 (opts bit 8): animated  → FILE when w*h > 4194304 or frames >= 501
      not animated (bit 6)                    → FILE when w*h >= 100,000,000 (opts+0x38)
      otherwise the file is copied unchanged (0x101354398) to "<CFUUID>.<suffix>" (".gif" when
      animated; the suffix is the original file's, 0x100289918), private EXIF removed on the
      copy (0x10132d324), contentInfo category = original (+0x1b1 = 1), animated (+0x1b0).
    w / h = QImageReader::size() (the stored size, before EXIF rotation)."""
    import uuid
    fmt = mac_image_format(data)
    if not fmt:
        return {"kind": None}
    if len(data) > MAC_IMAGE_SIZE_LIMIT:
        return {"kind": "file", "format": fmt, "reason": "larger than 20 MB"}
    im = _mac_open(data)
    w, h = im.size
    frames = int(getattr(im, "n_frames", 1) or 1)
    animated = frames > 1
    if animated and (w * h > MAC_ANIMATED_MAX_PIXELS or frames >= MAC_ANIMATED_MAX_FRAMES):
        return {"kind": "file", "format": fmt, "reason": "animation too large"}
    if not animated and w * h >= MAC_IMAGE_MAX_PIXELS:
        return {"kind": "file", "format": fmt, "reason": "more than 100,000,000 pixels"}
    base = os.path.basename((name or "").replace("\\", "/"))
    suffix = base.rsplit(".", 1)[1] if "." in base else ""
    copy_name = str(uuid.uuid4()).upper() + (".gif" if animated else "." + suffix)
    body = mac_remove_private_exif(data) if fmt == MAC_IMAGE_JPEG else data
    return {"kind": "image", "format": fmt, "width": w, "height": h, "animated": animated,
            "frames": frames, "upload_name": copy_name, "body": body, "file_name": base}


def mac_image_params_json(name: str, reqseq: int, tomid: str) -> str:
    """0x10202970c for a flow-1 IMAGE task: type "image" (task type 1), then ver, name, oid
    ("reqseq"), reqseq, tomid, cat "original" (the params map has "original": contentInfo
    category / animated, 0x102029c28..c5c). No audlen / duration for images."""
    entries = [("type", "image"), ("ver", "2.0"), ("name", name), ("oid", "reqseq"),
               ("reqseq", str(int(reqseq))), ("tomid", tomid), ("cat", "original")]
    return "{" + ",".join(mac_json_string(k) + ":" + mac_json_string(v) for k, v in entries) + "}"


# ── Mac flow 2 pieces confirmed so far (not used for sending yet; AUDIT_MAC_MEDIA §7.5) ──

def mac_new_key_material() -> str:
    """0x100c95a8c: the item's stored "keyMaterial" (base64) or, when empty, 32 random bytes from
    E2EEUtil 0x1013b0b90 (0x1013af14c(32)), stored base64 (0x1013aabbc)."""
    return base64.b64encode(os.urandom(32)).decode()


def mac_encrypt_resource(data: bytes, km_b64: str, with_hash: bool = False) -> tuple[bytes, bytes]:
    """E2EEUtil 0x1013b0cfc: HKDF-SHA256(km, salt "", info "FileEncryption", 76) → AES-256 key,
    HMAC key, 12-byte nonce + big-endian counter 0 (0x1013b093c); AES-CTR over the file in 128 KiB
    reads; HMAC-SHA256 over the ciphertext, or — when a hash path is given (encryptContent w2 == 1,
    the video item) — over SHA-256 of each 128 KiB ciphertext chunk, which are also written to the
    "hash" file (0x1013b1a60); the 32-byte tag is appended (0x1013b1cf8). Returns (encrypted,
    hash file bytes or b"")."""
    enc = encrypt_media(data, km_b64, is_video=with_hash)
    ct = enc[:-32]
    hashes_ = b"".join(hashlib.sha256(ct[i:i + CHUNK]).digest() for i in range(0, len(ct), CHUNK)) if with_hash else b""
    return enc, hashes_


def mac_encrypted_path_name(org_path: str, hash_file: bool = False) -> str:
    """0x1013b2618: <cache>/enc/<QFileInfo::baseName>_<CFUUID>_encrypted (or _hash): the multipart
    filename of an encrypted resource (no extension → application/octet-stream)."""
    import uuid
    base = os.path.basename(org_path.replace("\\", "/")).split(".", 1)[0]
    return f"{base}_{str(uuid.uuid4()).upper()}_{'hash' if hash_file else 'encrypted'}"


def mac_media_content_info(plan: dict, file_name: str, size: int) -> str:
    """createContentMetadata, image, flow 2 (0x100c97234..0x100c97370): a fresh DataSet
    {category "original", animated (bool), extension = QFileInfo(fileName).suffix(), width,
    height (int, QImageReader size), fileSize (int64)} written by the CommLib JSON writer
    (0x101235be0: bool → true / false 0x1013ce8d0, ints decimal 0x1013ce3f0 / 0x1013ce778)."""
    base = os.path.basename((file_name or "").replace("\\", "/"))
    ext = base.rsplit(".", 1)[1] if "." in base else ""
    return ("{" + '"category":"original","animated":' + ("true" if plan["animated"] else "false")
            + ',"extension":' + mac_json_string(ext) + ',"width":%d,"height":%d,"fileSize":%d}'
            % (plan["width"], plan["height"], size))


def mac_image_flow2_metadata(plan: dict, file_name: str, size: int, oid: str) -> dict:
    """The image message's contentMetadata for flow 2, in insertion order: createContentMetadata
    clears the item's map (0x100c9710c; only FAILED_MESSAGE_ID / CHATCMD of a resend survive)
    and adds MEDIA_CONTENT_INFO, e2eeVersion 2, SID "emi", FILE_SIZE (0x100c97378..0x100c9744c);
    checkAndUpdateFileTranInfo adds OID = the main resource's x-obs-oid (0x101fcd0a4). The E2EE
    step then sets contentType and e2eeVersion and, after encrypting, e2eeMark (NativeE2EE)."""
    return {"MEDIA_CONTENT_INFO": mac_media_content_info(plan, file_name, size), "e2eeVersion": "2",
            "SID": "emi", "FILE_SIZE": str(int(size)), "OID": oid}


def mac_encrypted_params_json(name: str) -> str:
    """0x10202970c for an encrypted resource (vt+0x200: sid emi/emv/ema/emf → type "file"; no
    reqseq / tomid / oid / cat)."""
    return ("{" + ",".join(mac_json_string(k) + ":" + mac_json_string(v)
                           for k, v in (("type", "file"), ("ver", "2.0"), ("name", name))) + "}")


def mac_preview_size(w: int, h: int) -> tuple[int, int]:
    """0x1005e9c08(path, QSize(267, 339), mode 1, scale 1): target × max(devicePixelRatio, 2) =
    534 × 678, QSize::scaled(KeepAspectRatio) of QImageReader::size() (integer math), not larger
    than the image (scaled again to its size)."""
    def keep(sw, sh, tw, th):
        rw = th * sw // sh
        return (rw, th) if rw <= tw else (tw, tw * sh // sw)
    tw, th = keep(w, h, 534, 678)
    if tw > w or th > h:
        tw, th = keep(tw, th, w, h)
    return max(1, tw), max(1, th)


def mac_preview_jpeg(data: bytes) -> bytes:
    """checkMediaInfo kind 3 preview: QImageReader with autoTransform (EXIF orientation) and the
    scaled size above (applied to the stored size), first frame; an image with alpha is drawn on
    white (0x1005f0330), saved "JPG" quality 95 (0x1005f0400). Pillow here, so the pixels are not
    byte-identical to Qt's."""
    from PIL import Image, ImageOps
    im = _mac_open(data)
    im.seek(0)
    size = mac_preview_size(*im.size)
    im = im.convert("RGBA").resize(size, Image.LANCZOS)
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    bg = Image.new("RGB", im.size, (255, 255, 255))
    bg.paste(im, mask=im.split()[3])
    import io
    b = io.BytesIO()
    bg.save(b, "JPEG", quality=95)
    return b.getvalue()


def mac_preview_encrypted_name(local_id: str, sid: str = "emi") -> str:
    """The preview resource's multipart filename and "name" (AUDIT_MAC_MEDIA §9.1): encryptContent
    names it QFileInfo(thumbPath).baseName() + "_" + CFUUID + "_encrypted" (0x1013b2618). thumbPath
    is the preview's local cache file (FileTransManager vt+0x188 → 0x102011a6c) for the download item
    svc "talk", sid "emi", oid = the item's local id "l<UUID>": URL https://obs.line-apps.com/r/talk/
    emi/<id> split on "/" without empty parts (0x1013aa84c) → host + "/" + "/r/talk/emi/<id>", "//"
    → "/", SHA-1 lower-case hex (0x1013aa3d4: 0x1010d5fc4, IV 0xc3d2e1f0; 0x1013a9a9c) →
    <dir>/<hex[0]>/<hex[1:]>.eimg; baseName = hex[1:]. A flow-2 video's thumbnail is named the same
    way with sid "emv" (§15.1: download item sid "emv", oid = the item's local id)."""
    import uuid
    h = hashlib.sha1((f"obs.line-apps.com/r/talk/{sid}/" + local_id).encode()).hexdigest()
    return f"{h[1:]}_{str(uuid.uuid4()).upper()}_encrypted"


# ── Mac video / audio / groups / flow-2 files (AUDIT_MAC_MEDIA §10–§13) ──

# MediaCheck classifier 0x1005eb3c8, after the image check (0x1005eb6d0):
#   video magic (0x1005eb7a8) → AVFoundation (0x1001f3cf0); else lower-cased suffix in the set
#   0x105f04368 → FILE (0x1005eb9dc); else AVFoundation.
# 0x1005eb7a8 reads the first 16 bytes (zero-filled when shorter): "FLV\x01"; "RIFF" with
# "AVI LIST" at 8; or one of the 12 entries of table 0x103b8f622 (16-byte pattern + int16 length).
MAC_VIDEO_MAGIC = (
    (b"\x00\x00\x00\x18ftyp3gp5", 12), (b"\x00\x00\x00\x18ftypmp42", 12), (b"\x00\x00\x00\x18ftypmp42", 12),
    (b"\x00\x00\x00\x18ftypisom", 12), (b"\x00\x00\x00\x14ftyp", 8), (b"\x00\x00\x01\xba", 4),
    (b"\x00\x00\x01\xb7", 4), (b"\x00\x00\x01\xb9", 4), (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00", 16),
    (b"\x1a\x45\xdf\xa3\x93\x42\x82\x88matroska", 16), (b"\x1a\x45\xdf\xa3\xa3\x42\x86\x81\x01\x42\xf7", 11),
    (b"\x1a\x45\xdf\xa3", 4))
# Static initializer 0x100670ec8: the union of the lists at +0x360 (executables), +0x1d0 (sheets),
# +0x1f0 (slides), +0x210 (archives), +0x230 (docs), +0x250 (pdf), +0x308 (text), psd, ai, +0x2f0
# (images). Not in it: the video (+0x2b0) and audio (+0x2d0) lists.
MAC_FILE_SET = frozenset((
    "ade js psc1 mcf ps1xml isp msh adp jse psc2 mda ps2 hlp msh1 app ksh pst mdb ps2xml hpj msh2 asp lnk "
    "reg inf mdz hta mshxml bas mad scf vbp msc ins msh1xml bat maf scr grp vsw vbs msh2xml cer mag sct ps1 "
    "ws vsmacros msi chm mam shb mav wsc vbe msp cmd maq shs gadget vb its mst cnt mar tmp prg mde jar ops "
    "com mas url csh mdt maw osd cpl mat mdw der wsh exe pcd crt mau wsf fxp xbap prf pif xnk plg pl ocx efi "
    "fon drv dll sys dmg ipa apk pkg py rb "
    "xl xlsx xlsb xltx xls xla xlt xlw ods "
    "pptx ppt ppsx pps potx pot odp "
    "zip zipx rar 7z alz egg cab bh 001 arj lha lzh pma ace tar gz tgz bz bz2 tbz tbz2 xz txz lzma tlz z "
    "docx dotx doc dot pdf txt rtf hwp csv tsv psd ai png bmp jpg jpeg gif").split())
# MediaCheck options (table 0x103bdc840): video 0x10028ae28, audio 0x10028afec — outside → FILE
MAC_VIDEO_MAX_MS, MAC_VIDEO_MAX_BYTES = 300_000, 209_715_200      # opts+0x30, opts+0x20
MAC_AUDIO_MAX_MS, MAC_AUDIO_MAX_BYTES = 1_800_000, 31_457_280     # opts+0x28, opts+0x18
MAC_TRANSCODE_FLAG = "function.video.transcoding"                  # 0x100c9c930 (strcasecmp "Y")
MAC_GROUP_FLAG = "function.chatroom.multiple.image.grouping"       # 0x100305204 (u / c / r chats)
MAC_SQUARE_GROUP_FLAG = "function.square.chatroom.multiple.image.grouping"  # 0x100305274 (Square, 0x10033caf8)
MAC_GROUP_MAX = 10                                                 # 0x100c908b8, 0x101ceece4
MAC_GROUP_FIRST_GID = "0"                                          # 0x1058f5814 (updateMessageGroupId)
# containers AVFoundation may open whose result (tracks, duration) is not reproduced here
_MAC_AV_UNMODELLED = ((b"ID3", 0), (b"RIFF", 0), (b"FORM", 0), (b"caff", 0), (b"fLaC", 0), (b"OggS", 0),
                      (b"#!AMR", 0), (b"FLV\x01", 0), (b"\x1a\x45\xdf\xa3", 0), (b"\x00\x00\x01\xba", 0),
                      (b"\x00\x00\x01\xb3", 0), (b"\x30\x26\xb2\x75", 0), (b".snd", 0), (b"\x0b\x77", 0))


def mac_video_magic(data: bytes) -> bool:
    """0x1005eb7a8 on the first 16 bytes (zero-filled)."""
    head = data[:16].ljust(16, b"\x00")
    if head[:4] == b"FLV\x01":
        return True
    if head[:4] == b"RIFF" and head[8:16] == b"AVI LIST":
        return True
    return any(head[:n] == pat[:n] for pat, n in MAC_VIDEO_MAGIC)


def mac_av_probe(data: bytes) -> dict:
    """AVFoundation step 0x1001f3cf0 for an ISO-BMFF file (ftyp at 4, one moov, no moof):
      sec = (float)duration.value / (float)duration.timescale; sec > 0 → ms = (int)(sec * 1000.0f)
      (float32 math, truncation) → info+0x8; tracksWithMediaType: video > 0 → kind 1 (video), else
      audio > 0 → kind 2; neither → FILE.
    AVAsset.duration is taken as the movie header (mvhd) duration / timescale. Other containers
    AVFoundation can open (MP3 / WAV / AIFF / CAF / FLAC / Ogg / AMR / AVI / FLV / Matroska / MPEG-PS)
    raise MediaUnsupported; anything else has no audio / video track → FILE."""
    if data[4:8] == b"ftyp":
        top = [(t, a, b) for t, a, b in _mp4_boxes(data)]
        types = [t for t, _, _ in top]
        if types.count(b"moov") != 1 or b"moof" in types:
            raise MediaUnsupported("this MP4 / MOV has no single movie box (fragmented or damaged): what "
                                   "AVFoundation reports for it is not reproduced; nothing was sent")
        _, ms_, me_ = next(x for x in top if x[0] == b"moov")
        timescale = duration = None
        video = audio = 0
        for t, a, b in _mp4_boxes(data, ms_, me_):
            if t == b"mvhd" and b - a >= 20:
                if data[a] == 1 and b - a >= 32:
                    timescale, duration = struct.unpack_from(">IQ", data, a + 20)
                else:
                    timescale, duration = struct.unpack_from(">II", data, a + 12)
            elif t == b"trak":
                for t2, a2, b2 in _mp4_boxes(data, a, b):
                    if t2 != b"mdia":
                        continue
                    for t3, a3, b3 in _mp4_boxes(data, a2, b2):
                        if t3 == b"hdlr" and b3 - a3 >= 12:
                            h = data[a3 + 8:a3 + 12]
                            video += h == b"vide"
                            audio += h == b"soun"
        if not timescale or duration is None:
            raise MediaUnsupported("this MP4 / MOV has no usable movie header (mvhd): AVFoundation's duration "
                                   "for it is not reproduced; nothing was sent")
        sec = _f32(_f32(float(duration)) / _f32(float(timescale)))
        ms = int(_f32(sec * 1000.0)) if sec > 0 else 0
        if ms > 0x7FFFFFFF:
            ms = 0
        kind = "video" if video else "audio" if audio else None
        return {"kind": kind, "duration_ms": ms, "seconds": duration / timescale, "video_tracks": video,
                "audio_tracks": audio}
    head = data[:16]
    if any(head[o:o + len(m)] == m for m, o in _MAC_AV_UNMODELLED) or \
            (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0) or mac_video_magic(data) or \
            (data[:1] == b"\x47" and data[188:189] == b"\x47"):
        raise MediaUnsupported("LINE for Mac hands this file to AVFoundation (0x1001f3cf0) to decide video / "
                               "audio / file; its result for this container is not reproduced (only MP4 / MOV "
                               "/ M4A are); nothing was sent")
    return {"kind": None, "duration_ms": 0, "seconds": 0.0, "video_tracks": 0, "audio_tracks": 0}


def mac_classify(data: bytes, name: str) -> dict:
    """MediaCheck (0x10028703c) for one dropped / picked file: {"kind": "image" | "video" |
    "audio" | "file", ...}. Image: mac_image_plan. Then 0x1005eb3c8 as above, then the video check
    0x10028ae28 (1 <= ms <= 300,000, size <= 200 MB) or the audio check 0x10028afec (1 <= ms <=
    1,800,000, size <= 30 MB); a failed check sends the file as a FILE."""
    plan = mac_image_plan(data, name)
    if plan["kind"]:
        return plan
    ext = os.path.splitext(os.path.basename((name or "").replace("\\", "/")))[1][1:].lower()
    if not mac_video_magic(data) and ext in MAC_FILE_SET:
        return {"kind": "file", "reason": None}
    try:
        av = mac_av_probe(data)
    except MediaUnsupported as e:
        # not a single-moov MP4 / MOV / M4A: ffprobe stands in for AVFoundation (§15.4)
        if not mac_ff("ffprobe"):
            raise MediaUnsupported(str(e).replace("; nothing was sent", "") + "; other containers go through "
                                   "ffprobe, which " + MAC_FF_MISSING + "; nothing was sent") from None
        av = mac_ffprobe_av(data, name)
    else:
        if av["kind"] is None and data[4:8] != b"ftyp" and mac_ff("ffprobe"):
            av = mac_ffprobe_av(data, name)               # the app asks AVFoundation about any other file
    ms = av["duration_ms"]
    if av["kind"] == "video":
        if 1 <= ms <= MAC_VIDEO_MAX_MS and len(data) <= MAC_VIDEO_MAX_BYTES:
            return {"kind": "video", "duration_ms": ms, "seconds": av.get("seconds", ms / 1000.0),
                    "container": av.get("format", "mp4")}
        return {"kind": "file", "reason": "video longer than 5 minutes / without duration"}
    if av["kind"] == "audio":
        if 1 <= ms <= MAC_AUDIO_MAX_MS and len(data) <= MAC_AUDIO_MAX_BYTES:
            return {"kind": "audio", "duration_ms": ms, "seconds": av.get("seconds", ms / 1000.0),
                    "container": av.get("format", "mp4")}
        return {"kind": "file", "reason": "audio longer than 30 minutes, larger than 30 MB or without duration"}
    if av.get("format") in MAC_AVF_NOT_OPENED:
        return {"kind": "file", "reason": f"AVFoundation does not open {av['format']} (duration 0)"}
    return {"kind": "file", "reason": None}


def mac_av_params_json(kind: str, name: str, reqseq: int, tomid: str, duration_ms: int) -> str:
    """0x10202970c for a flow-1 VIDEO / AUDIO task: type "video" / "audio", ver, name, oid "reqseq",
    reqseq, tomid, then "audlen" and "duration" = contentInfo duration (both written when > 0,
    0x10201f490..0x10201f4d8); all values strings (0x1013a83a8)."""
    entries = [("type", kind), ("ver", "2.0"), ("name", name), ("oid", "reqseq"), ("reqseq", str(int(reqseq))),
               ("tomid", tomid)]
    if duration_ms > 0:
        entries += [("audlen", str(int(duration_ms))), ("duration", str(int(duration_ms)))]
    return "{" + ",".join(mac_json_string(k) + ":" + mac_json_string(v) for k, v in entries) + "}"


def mac_group_talk_meta(metadata: dict) -> str:
    """X-Talk-Meta of a grouped flow-1 image (uploadContent 0x101fca154..0x101fca3ac → 0x101cfc7d0):
    a new ChatMessage with only contentMetadata set (0x102e3fee4), converted to the Thrift Message
    (0x102a69404, only present keys) and written by Message::write (0x10284c288): field 18 map
    <string, string> (std::map, so keys sorted), stop; base64 (0x1013ae97c); DataSet {"message": b64}
    → JSON → base64 (the same wrapper as talk_meta)."""
    items = sorted((str(k).encode(), str(v).encode()) for k, v in metadata.items())
    buf = _tbinary_field(13, 18) + struct.pack(">bbi", 11, 11, len(items))
    for k, v in items:
        buf += struct.pack(">i", len(k)) + k + struct.pack(">i", len(v)) + v
    buf += b"\x00"
    inner = base64.b64encode(buf).decode()
    return base64.b64encode(('{"message":' + mac_json_string(inner) + "}").encode()).decode()


def mac_group_plan(kinds: list) -> list[list[int]]:
    """ChatMessageSender 0x100c908b8: walk the ready items in order; an item is groupable when it
    is a still image (FileChatMessageSendItem vt+0x70 = 0x100c9fe40: kind 3 and not animated);
    consecutive groupable items are collected and flushed at 10 or at the last item, a
    non-groupable item flushes; a flush with fewer than 2 items makes no group (0x100c913f0).
    Returns the index lists of the groups (1-based GSEQ in list order, GTOTAL = len)."""
    groups, cur = [], []
    for i, groupable in enumerate(kinds):
        if groupable:
            cur.append(i)
            if len(cur) == MAC_GROUP_MAX:
                groups.append(cur)
                cur = []
        else:
            if len(cur) >= 2:
                groups.append(cur)
            cur = []
    if len(cur) >= 2:
        groups.append(cur)
    return groups


def mac_file_flow2_metadata(size: int, oid: str) -> dict:
    """A FILE message's contentMetadata for flow 2: e2eeVersion 2 (the flow check continuation
    0x100d01134..0x100d0116c, every kind), then createContentMetadata's file branch: SID "emf",
    FILE_SIZE (no FILE_NAME: 0x100c9d660 adds it only for flow ≠ 2); OID = x-obs-oid of the
    upload (checkAndUpdateFileTranInfo 0x101fcd0a4). The fileName and keyMaterial go into the E2EE
    body (encryptE2EEMessageInternal 0x101d23628 / 0x101d23808)."""
    return {"e2eeVersion": "2", "SID": "emf", "FILE_SIZE": str(int(size)), "OID": oid}


# ── Mac: other containers (ffprobe) and the flow-2 video (AUDIT_MAC_MEDIA §15) ──
#
# AVFoundation is the app's judge for every file that is not an image or in MAC_FILE_SET. Outside
# MP4 / MOV / M4A (parsed here in pure Python) ffprobe stands in for it, limited to what §15.4
# measured on macOS 15: the containers AVFoundation opens, the ones it does not (duration 0 →
# FILE), and the duration as the sum of the packet durations. The flow-2 video thumbnail (§15.1)
# is cut with ffmpeg and encoded by Pillow with ImageIO's JPEG layout.

MAC_FF_DIR = "/opt/homebrew/bin"
MAC_FF_MISSING = (
    "needs ffmpeg / ffprobe (install with `winget install Gyan.FFmpeg`)"
    if os.name == "nt" else
    "needs ffmpeg / ffprobe (looked in /opt/homebrew/bin and PATH; install with `brew install ffmpeg`)"
)
MAC_FF_TIMEOUT_S = 300
# ffprobe format_name of the containers AVFoundation opens (§15.4: MP4/MOV/3GP/M4A, MP3, MP2,
# ADTS AAC, AC3, EAC3, AIFF, AU, CAF, FLAC, AMR, WAV, Ogg Vorbis / Opus, MPEG-PS, MPEG-TS)
MAC_AVF_FORMATS = frozenset(("mov,mp4,m4a,3gp,3g2,mj2", "mp3", "aac", "ac3", "eac3", "aiff", "au", "caf", "flac",
                             "amr", "wav", "ogg", "mpeg", "mpegts"))
# … and of the ones it does not open (duration 0 → FILE): AVI, FLV, MKV / WebM, WMV / WMA (ASF)
MAC_AVF_NOT_OPENED = frozenset(("avi", "flv", "matroska,webm", "asf"))
MAC_AVF_OGG_CODECS = frozenset(("vorbis", "opus"))
MAC_THUMB_MAX = 500                     # 0x100c9c2e4: QSize(500, 500)
# ImageIO's default JPEG (CGImageDestination, no properties; §15.1): quantization tables
# (natural order, as Pillow's qtables), restart interval = one MCU row
MAC_THUMB_QTABLES = (
    (2, 2, 2, 3, 5, 6, 8, 10, 2, 2, 2, 3, 5, 6, 8, 10, 2, 2, 3, 5, 6, 8, 10, 12, 3, 3, 5, 6, 8, 10, 12, 14,
     5, 5, 6, 8, 10, 12, 14, 15, 6, 6, 8, 10, 12, 14, 15, 15, 8, 8, 10, 12, 14, 15, 15, 15, 10, 10, 12, 14,
     15, 15, 15, 15),
    (2, 2, 4, 7, 16, 16, 16, 16, 2, 4, 4, 11, 16, 16, 16, 16, 4, 4, 9, 16, 16, 16, 16, 16, 7, 11, 16, 16, 16,
     16, 16, 16) + (16,) * 32)
# the APP2 ICC profiles AVFoundation attaches (Apple "Composite NTSC" / "HDTV"), zlib + base64
_MAC_THUMB_ICC_SD = (
    "eNpjYGDKSCwoyGESYGDIzSspCnJ3UoiIjFJgv8rAwsAIgYnJxQWOAQE+DEAAo1HBt2tAdUBwWRdkFgNpgDsltTiZgYGRA8jOTC4o"
    "KgGygZhBqbykAMSeAWSLFAEdBWSvAbHTIewDIHYShH0FrCYkyBnIfgFk85Ulp4P0/gCyDfJSMvMYGJg0gGy7JCQ16UhsiBvAgN85"
    "P7cgvzizJFXBLyTYmYHqoCS1AuQ/Buf8gsqizPSMEgUjAwNzBUdg0KUqeOYl6wHlQHEAUf05EBy2jGJnEGJZkxgYLID+Z65DiKWs"
    "YGDYwsXAIJ6IEFOfzcAgbMbAsMM3ubSoDGo9I+M3BgZI+ED4kLgDsxhwsSFhCAZA8xZ6MDCEA+3yj2FgmBEEtGcdA4PgGwaGAF4G"
    "hhBLBsZvLHAMBQDLjFYP")
_MAC_THUMB_ICC_HD = (
    "eNqtkc1LAkEYxp81w4t9HCQ6LhHSoUIM+rgEalCBB5MlKoJYR12FWpfdzYqudRfqkJ1Cr53r6h9QdOgLIjp3lyQI2d7ZsbRDh6Bn"
    "GOY377zzzswzgOdYNYxNTz+wpdtmcj4qr6yuyb57eCGJpjLLiCQScZC+xp9qPFAe6XaM18Lf5E9nLAZIAeINZpg2MXUM7dgG5xPi"
    "gEmXIj7nrAmucU4JvnNzlGSM+JW4t8g0vvedOKSn8zrgGSGeZTk1TZwjHk115GsdLO7jqnthTlnGP8vO7PL3IVYw9sy8lrPlcCg0"
    "JUfIuoy8qLNxWuN/ILLrS6630sBVO1aoANNvQFepHUuVgctDYPCpHRs+A/oOgIsbtm0WW8dLUgMQ/oi5+DuX8BsLD11NAtVHQNkH"
    "4tdA+RQIZumcdSDRQ/EZSA3vd2/Jyk6ERS1/lGx9cZx6EPAdAc2S43xUHKdZpfc8AzX9E5iKaGM=")


def mac_ff(tool: str) -> str | None:
    """Path of ffmpeg / ffprobe: bundled bin/, then Homebrew (/opt/homebrew/bin, /usr/local/bin), then PATH."""
    import shutil
    import sys
    override = os.environ.get("LINE_FFMPEG_DIR", "").strip()
    if override.lower() == "none":
        return None
    if override:
        ext = ".exe" if sys.platform == "win32" else ""
        cand = os.path.join(override, tool + ext)
        return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None
    bundled = _bundled_tool(tool)
    if bundled:
        return bundled
    for d in (MAC_FF_DIR, "/usr/local/bin"):
        p = os.path.join(d, tool)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which(tool)


def _mac_ff_run(args: list, timeout: float = MAC_FF_TIMEOUT_S) -> tuple[int, bytes, bytes]:
    import subprocess
    r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


class _MacTempMedia:
    """The bytes as a temporary file (ffprobe / ffmpeg read files), with the original suffix."""

    def __init__(self, data: bytes, name: str):
        self.data = data
        ext = os.path.splitext(os.path.basename((name or "").replace("\\", "/")))[1]
        self.suffix = ext if ext and len(ext) <= 16 and ext[1:].isalnum() else ""

    def __enter__(self) -> str:
        import tempfile
        fd, self.path = tempfile.mkstemp(prefix="line-mac-media-", suffix=self.suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(self.data)
        return self.path

    def __exit__(self, *exc):
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _mac_ffprobe_json(ffprobe: str, path: str, *args: str) -> dict | None:
    code, out, _ = _mac_ff_run([ffprobe, "-v", "error", *args, "-of", "json", path])
    if code != 0:
        return None
    try:
        return json.loads(out.decode("utf-8", "replace") or "{}")
    except ValueError:
        return None


def _mac_float_ms(sec) -> int:
    """0x1001f3cf0: sec > 0 → ms = (int)(sec * 1000.0f), float32 math."""
    s = _f32(float(sec))
    if not s > 0:
        return 0
    ms = int(_f32(s * 1000.0))
    return ms if ms <= 0x7FFFFFFF else 0


def mac_ffprobe_av(data: bytes, name: str) -> dict:
    """AVFoundation step 0x1001f3cf0 for a container that is not parsed in pure Python, through
    ffprobe (§15.4): not readable / no duration → no tracks (FILE); AVI / FLV / MKV / WebM / WMV /
    WMA → FILE (AVFoundation does not open them); the containers AVFoundation opens → video when a
    video track (not cover art) exists, else audio; duration = the longest track's sum of packet
    durations (matches AVFoundation for AAC / MP3 / MP2 / AMR / AC3 / EAC3 / PCM; FLAC and Ogg come
    out some tens of ms shorter). Anything else ffprobe recognises raises MediaUnsupported."""
    from fractions import Fraction
    ffprobe = mac_ff("ffprobe")
    if not ffprobe:
        raise MediaUnsupported("deciding video / audio / file for this container (AVFoundation in the app, "
                               "0x1001f3cf0) " + MAC_FF_MISSING + "; nothing was sent")
    none = {"kind": None, "duration_ms": 0, "seconds": 0.0, "video_tracks": 0, "audio_tracks": 0}
    with _MacTempMedia(data, name) as path:
        info = _mac_ffprobe_json(ffprobe, path, "-show_format", "-show_streams")
        fmt = ((info or {}).get("format") or {}).get("format_name") or ""
        if not fmt:
            return none                                   # AVFoundation: no duration → FILE
        if fmt in MAC_AVF_NOT_OPENED:
            return {**none, "format": fmt}
        if fmt not in MAC_AVF_FORMATS:
            if fmt in ("image2", "tty") or fmt.endswith("_pipe"):
                return {**none, "format": fmt}            # a still image / text: no tracks
            raise MediaUnsupported(f"ffprobe reads this file as {fmt!r}; what AVFoundation (0x1001f3cf0) makes of "
                                   "that container was not measured; nothing was sent")
        streams = (info or {}).get("streams") or []
        av = {}
        for s in streams:
            if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
                av[int(s["index"])] = ("video", s)
            elif s.get("codec_type") == "audio":
                av[int(s["index"])] = ("audio", s)
        if fmt == "ogg" and any(s.get("codec_name") not in MAC_AVF_OGG_CODECS for _, s in av.values()):
            raise MediaUnsupported("only Ogg Vorbis / Opus were measured against AVFoundation; nothing was sent")
        if not av:
            return {**none, "format": fmt}
        code, out, _ = _mac_ff_run([ffprobe, "-v", "error", "-show_entries", "packet=stream_index,duration",
                                    "-of", "csv=p=0", path])
    if code != 0:
        return {**none, "format": fmt}
    tbs, rates = {}, {}
    for idx, (k, s) in av.items():
        try:
            num, den = (int(x) for x in str(s.get("time_base") or "0/1").split("/"))
        except ValueError:
            continue
        if den and num > 0:
            tbs[idx] = Fraction(num, den)
            if k == "audio" and str(s.get("sample_rate") or "").isdigit() and int(s["sample_rate"]) > 0:
                rates[idx] = int(s["sample_rate"])
    sums = collections.Counter()
    for line in out.decode("ascii", "replace").splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit() and int(parts[0]) in tbs:
            idx, d = int(parts[0]), Fraction(int(parts[1])) * tbs[int(parts[0])]
            if idx in rates:          # whole samples per packet (raw AC3 / MP2 packets carry 1/90000 rounding)
                d = Fraction(round(d * rates[idx]), rates[idx])
            sums[idx] += d
    sec = max(sums.values(), default=Fraction(0))
    video = sum(1 for k, _ in av.values() if k == "video")
    audio = sum(1 for k, _ in av.values() if k == "audio")
    return {"kind": "video" if video else "audio", "duration_ms": _mac_float_ms(sec), "seconds": float(sec),
            "video_tracks": video, "audio_tracks": audio, "format": fmt}


def mac_video_flow2_metadata(duration_ms: int, size: int, oid: str) -> dict:
    """A flow-2 VIDEO message's contentMetadata (§15.2): e2eeVersion 2 (0x100d01134), then
    createContentMetadata 0x100c964e0 adds SID "emv", DURATION (info+0x8, int), FILE_SIZE
    (info+0xa8) to the kept local map; OID from the main upload (0x101fcd0a4). The E2EE body is
    {"keyMaterial"} only (no contentInfo fileName, 0x101d23808)."""
    return {"e2eeVersion": "2", "SID": "emv", "DURATION": str(int(duration_ms)), "FILE_SIZE": str(int(size)),
            "OID": oid}


# ── Mac: flow-2 audio (AUDIT_MAC_MEDIA §15.3, §17.1) ──
MAC_AUDIO_LIMIT = 16000           # no video track: audio bitrate / sample-rate ceiling (0x1001f4d54, 0x1001f4d90)
MAC_AUDIO_FALLBACK_BPS = 14000    # 16000 - 2000 (0x1001f54c0)
MAC_AUDIO_EXT = "m4a"             # global QString 0x105eb31b0 = "m4a" (0x1001e184c); video: 0x105eb3190 = "mp4"


def mac_audio_transcode_plan(name: str, bitrate: float, sample_rate: int) -> dict | None:
    """0x1001f4a0c for a file without a video track: None ("[Transcode] not need transcode") when
    the path ends with ".m4a" (case-sensitive, 0x1001f50ec), the audio track's estimated data
    rate ≤ 16000 and its sample rate ≤ 16000; else the AVAssetExportSession audio settings
    (0x1001f54c0..0x1001f557c): AVFormatIDKey 'aac ' (NSNumber 0x105eaae20), 1 channel,
    sample rate min(16000, source), bit rate = source if 0 < source < 16000 (fcvtzs) else 14000."""
    if name.endswith(".m4a") and not bitrate > MAC_AUDIO_LIMIT and not sample_rate > MAC_AUDIO_LIMIT:
        return None
    br = int(bitrate) if 0 < bitrate < MAC_AUDIO_LIMIT else MAC_AUDIO_FALLBACK_BPS
    return {"format": "aac", "channels": 1, "sample_rate": min(MAC_AUDIO_LIMIT, int(sample_rate)), "bitrate": br}


def mac_audio_probe(data: bytes, name: str) -> tuple[float, int]:
    """(estimated data rate in bit/s, sample rate) of the first audio track — what 0x1001f6944 /
    0x1001f6688 read from AVFoundation; ffprobe stands in (stream bit_rate, else the container's)."""
    ffprobe = mac_ff("ffprobe")
    if not ffprobe:
        raise MediaUnsupported("the flow-2 audio check (AVFoundation in the app, 0x1001f4a0c) " + MAC_FF_MISSING
                               + "; nothing was sent")
    with _MacTempMedia(data, name) as path:
        info = _mac_ffprobe_json(ffprobe, path, "-select_streams", "a:0", "-show_entries",
                                 "stream=bit_rate,sample_rate:format=bit_rate")
    st = ((info or {}).get("streams") or [None])[0]
    if not st:
        raise MediaUnsupported("ffprobe found no audio track; nothing was sent")

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0
    br = num(st.get("bit_rate")) or num(((info or {}).get("format") or {}).get("bit_rate"))
    return br, int(num(st.get("sample_rate")))


def mac_audio_transcode(data: bytes, name: str, plan: dict) -> bytes:
    """The CustomAssetExportSession M4A (AVFileTypeAppleM4A, shouldOptimizeForNetworkUse, empty
    metadata) made "similar" with ffmpeg: AAC, plan channels / sample rate / bit rate, no
    metadata, moov first, M4A brand (-f ipod)."""
    import tempfile
    ffmpeg = mac_ff("ffmpeg")
    if not ffmpeg:
        raise MediaUnsupported("the flow-2 audio transcode (AVFoundation in the app, 0x1001f4190) " + MAC_FF_MISSING
                               + "; nothing was sent")
    with _MacTempMedia(data, name) as path:
        out = tempfile.mktemp(suffix="." + MAC_AUDIO_EXT)
        try:
            code, _, err = _mac_ff_run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", path, "-map", "0:a:0", "-vn",
                                        "-c:a", "aac", "-ac", str(plan["channels"]), "-ar", str(plan["sample_rate"]),
                                        "-b:a", str(plan["bitrate"]), "-map_metadata", "-1", "-movflags",
                                        "+faststart", "-f", "ipod", out])
            if code != 0 or not os.path.isfile(out):
                raise MediaUnsupported("the flow-2 audio transcode failed (" + err.decode("utf-8", "replace")[-300:]
                                       + "); nothing was sent")
            with open(out, "rb") as f:
                return f.read()
        finally:
            if os.path.exists(out):
                os.unlink(out)


def mac_audio_flow2_metadata(duration_ms: int, size: int, oid: str) -> dict:
    """A flow-2 AUDIO message's contentMetadata (§15.2): e2eeVersion 2, then createContentMetadata
    0x100c964e0: SID "ema", DURATION (info+0x8), FILE_SIZE (info+0xa8) — of the transcoded file
    when there was one (the new MediaCheck info replaces item+0x268, 0x100d03354); OID from the
    upload. E2EE body {"keyMaterial"} only."""
    return {"e2eeVersion": "2", "SID": "ema", "DURATION": str(int(duration_ms)), "FILE_SIZE": str(int(size)),
            "OID": oid}


# ── Mac: video transcoding (configMap function.video.transcoding = Y, AUDIT_MAC_MEDIA §18) ──
MAC_VIDEO_POLICY_KEY = "function.video.transcoding.policy"         # 0x1001f4988
MAC_VIDEO_EXT = "mp4"                                              # global QString 0x105eb3190 (0x1001e17a8)
MAC_VIDEO_POLICY_DEFAULTS = {"width": 960, "height": 540, "bitrate": 1.8, "audio_bitrate": 96.0,
                             "profile": "baseline"}               # 0x1001f65b4 value(key, default)
MAC_VIDEO_MIN_BOX = (640, 480)                                     # 0x1001f502c..0x1001f5050
# policy profile (toLower, case-sensitive compare, 0x1001f4e34..0x1001f4f38) → AVVideoProfileLevelKey;
# anything else (the default "baseline" included) → @"" (CFString 0x105ea9940)
MAC_VIDEO_PROFILES = {"base": ("baseline", "3.1"), "main": ("main", "4.1"), "high": ("high", "4.0")}
_MAC_PROFILE_IDC = {66: "base", 77: "main", 100: "high"}           # 0x1001f561c (88 / 101 → @"")
_QT_INT = re.compile(r"[+-]?[0-9]+")
_QT_DOUBLE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def mac_video_policy_map(raw) -> dict:
    """0x1005eaf00: split on "," then each part on "="; fewer than 2 pieces → skipped; key = piece
    0, value = piece 1 (more pieces ignored); later keys overwrite; no trimming."""
    out = {}
    for part in str(raw or "").split(","):
        pieces = part.split("=")
        if len(pieces) >= 2:
            out[pieces[0]] = pieces[1]
    return out


def _qt_to_int(s: str) -> int:
    """QVariant(QString).toInt(): a decimal int32 (surrounding whitespace ignored), else 0."""
    t = s.strip()
    if not _QT_INT.fullmatch(t):
        return 0
    v = int(t)
    return v if -0x80000000 <= v <= 0x7FFFFFFF else 0


def _qt_to_double(s: str) -> float:
    """QVariant(QString).toDouble(): a decimal number (surrounding whitespace ignored), else 0."""
    t = s.strip()
    return float(t) if _QT_DOUBLE.fullmatch(t) else 0.0


def mac_video_policy(raw) -> dict:
    """0x1001f4a0c's policy: width / height (toInt, 960 / 540), bitrate (toDouble, 1.8 → Mbit/s),
    audio_bitrate (toDouble, 96 → kbit/s), profile (toString().toLower(), "baseline"); a key that
    is present but not a number reads 0 (not the default). Max box = (width, height) unless
    width < 640 or height < 480 → 640×480. profile = "base" / "main" / "high" or "" (@"")."""
    m = mac_video_policy_map(raw)
    d = MAC_VIDEO_POLICY_DEFAULTS
    w = _qt_to_int(m["width"]) if "width" in m else d["width"]
    h = _qt_to_int(m["height"]) if "height" in m else d["height"]
    br = _qt_to_double(m["bitrate"]) if "bitrate" in m else d["bitrate"]
    abr = _qt_to_double(m["audio_bitrate"]) if "audio_bitrate" in m else d["audio_bitrate"]
    prof = (m["profile"] if "profile" in m else d["profile"]).lower()
    max_w, max_h = MAC_VIDEO_MIN_BOX if w < MAC_VIDEO_MIN_BOX[0] or h < MAC_VIDEO_MIN_BOX[1] else (w, h)
    return {"width": w, "height": h, "bitrate": br, "audio_bitrate": abr, "profile_name": prof,
            "profile": prof if prof in MAC_VIDEO_PROFILES else "", "max_width": max_w, "max_height": max_h,
            "video_limit": int(br * 1000 * 1000), "audio_limit": int(abr * 1000.0)}


def _qsize_keep(sw: int, sh: int, tw: int, th: int) -> tuple[int, int]:
    """QSize(sw, sh).scaled(tw, th, Qt::KeepAspectRatio), Qt's integer math."""
    if sw <= 0 or sh <= 0:
        return tw, th
    rw = th * sw // sh
    return (rw, th) if rw <= tw else (tw, tw * sh // sw)


def mac_video_probe(data: bytes, name: str) -> dict:
    """What 0x1001f4a0c reads from AVFoundation (§18.2), through ffprobe: the first video track's
    FourCC (codec_tag_string), avcC profile_idc (extradata byte 1; 66 / 77 / 88 / 100, else 101),
    coded size (swapped when the display matrix turns ±90°), pixel aspect, estimated data rate;
    the first audio track's data rate / sample rate / channels; the number of audio tracks."""
    ffprobe = mac_ff("ffprobe")
    if not ffprobe:
        raise MediaUnsupported("the video transcode check (AVFoundation in the app, 0x1001f4a0c) " + MAC_FF_MISSING
                               + "; nothing was sent")
    with _MacTempMedia(data, name) as path:
        info = _mac_ffprobe_json(ffprobe, path, "-show_streams", "-show_data", "-show_format")
        streams = (info or {}).get("streams") or []
        vids = [s for s in streams if s.get("codec_type") == "video"
                and not (s.get("disposition") or {}).get("attached_pic")]
        auds = [s for s in streams if s.get("codec_type") == "audio"]
        for s in (vids[:1] + auds[:1]):
            if not s.get("bit_rate"):                 # estimatedDataRate ≈ track bytes · 8 / duration
                pk = _mac_ffprobe_json(ffprobe, path, "-select_streams", str(s["index"]), "-show_entries",
                                       "packet=size:stream=duration")
                try:
                    dur = float(((pk or {}).get("streams") or [{}])[0].get("duration") or 0)
                    total = sum(int(p.get("size") or 0) for p in (pk or {}).get("packets") or ())
                    s["bit_rate"] = total * 8 / dur if dur > 0 else 0
                except (TypeError, ValueError):
                    pass
    if not vids:
        raise MediaUnsupported("ffprobe found no video track; nothing was sent")
    v = vids[0]

    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return 0.0
    ext = re.findall(r"^[0-9a-f]{8}: ((?:[0-9a-f]{2,4} ?)+)", str(v.get("extradata") or ""), re.M)
    extradata = bytes.fromhex("".join(e.replace(" ", "") for e in ext)) if ext else b""
    idc = extradata[1] if len(extradata) >= 2 else 0
    rot = 0
    for sd in v.get("side_data_list") or ():
        if "rotation" in sd:
            rot = int(num(sd["rotation"]))
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if abs(rot) % 360 in (90, 270):
        w, h = h, w
    sar = str(v.get("sample_aspect_ratio") or "1:1")
    a = auds[0] if auds else {}
    return {"fourcc": str(v.get("codec_tag_string") or ""), "profile_idc": idc if idc in (66, 77, 88, 100) else 101,
            "width": w, "height": h, "rotation": rot, "square_pixels": sar in ("1:1", "0:1"),
            "video_bitrate": num(v.get("bit_rate")), "audio_tracks": len(auds),
            "audio_bitrate": num(a.get("bit_rate")), "sample_rate": int(num(a.get("sample_rate"))),
            "channels": int(num(a.get("channels")))}


def mac_video_transcode_plan(name: str, probe: dict, policy: dict) -> dict | None:
    """0x1001f4a0c with a video track. None ("not need transcode", §18.3) when the path ends with
    ".mp4" (case-sensitive), the FourCC contains "avc", video rate ≤ (int)(bitrate·10⁶), the
    source profile (avcC profile_idc → 0x1001f561c) equals the policy's (@"" == @""), coded
    width / height ≤ the max box and audio rate ≤ (int)(audio_bitrate·1000) (no audio → 0).
    Else the export settings (§18.4): coded size, QSize::scaled(KeepAspectRatio) into the box
    when either side is over; AverageBitRate = rate if rate < limit else limit − 100000;
    ProfileLevel = the policy's; audio AAC, source channels / sample rate, bit rate r = rate if
    0 < rate < audio limit else audio limit − 8000, then r > 0 → max(r, 66000)."""
    vlim, alim = policy["video_limit"], policy["audio_limit"]
    w, h = probe["width"], probe["height"]
    src_prof = _MAC_PROFILE_IDC.get(probe["profile_idc"], "")
    if (name.endswith(".mp4") and "avc" in probe["fourcc"] and not probe["video_bitrate"] > vlim
            and src_prof == policy["profile"] and w <= policy["max_width"] and h <= policy["max_height"]
            and not (probe["audio_bitrate"] if probe["audio_tracks"] else 0) > alim):
        return None
    if w > policy["max_width"] or h > policy["max_height"]:
        w, h = _qsize_keep(w, h, policy["max_width"], policy["max_height"])
    vr = probe["video_bitrate"]
    vbr = int(vr) if vr < vlim else vlim - 100000
    plan = {"width": w, "height": h, "video_bitrate": vbr, "profile": policy["profile"], "audio": None}
    if probe["audio_tracks"]:
        ar = probe["audio_bitrate"]
        r = int(ar) if 0 < ar < alim else alim - 8000
        if r > 0:
            r = max(r, 66000)
        plan["audio"] = {"channels": probe["channels"], "sample_rate": probe["sample_rate"], "bitrate": r}
    return plan


def mac_video_transcode_refusal(probe: dict, plan: dict) -> str | None:
    """Why the app's export cannot be reproduced (None when it can)."""
    if not plan["profile"]:
        return ("the transcoding policy's profile maps to @\"\" (the default \"baseline\" and anything but "
                "base / main / high, 0x1001f4e34): the app hands AVVideoProfileLevelKey = @\"\" to "
                "AVAssetWriterInput (0x1001f28ac), which throws NSInvalidArgumentException, so the app produces "
                "no video")
    if not probe["square_pixels"]:
        return ("the video has non-square pixels: the app's composition (0x1001f33b0) renders naturalSize into a "
                "size taken from the coded dimensions, and how AVAssetWriterInput then scales that frame was not "
                "traced")
    if probe["audio_tracks"] > 1:
        return "the video has more than one audio track: the app mixes them (AVAssetReaderAudioMixOutput), not modelled"
    if plan["video_bitrate"] <= 0 or (plan["audio"] and plan["audio"]["bitrate"] <= 0):
        return "the policy gives a bit rate ≤ 0, which AVFoundation's behaviour for was not measured"
    if plan["audio"] and (plan["audio"]["channels"] <= 0 or plan["audio"]["sample_rate"] <= 0):
        return "ffprobe could not read the audio track's channels / sample rate"
    return None


def mac_video_transcode(data: bytes, name: str, plan: dict) -> bytes:
    """CustomAssetExportSession (0x1001f24e0) made "similar" with ffmpeg: upright (autorotate, the
    composition's preferredTransform), scaled to plan width × height, SAR 1, 30 fps (frameDuration
    1/30, 0x1001f326c), libx264 at the policy profile / level and plan bit rate; AAC with the
    source channels / sample rate and plan bit rate; no metadata; moov first; MP4.
    H.264 4:2:0 cannot code an odd width / height (crop units are 2 luma samples; ffmpeg's
    h264_metadata refuses an odd crop), so an odd side is padded by one black column / row."""
    import tempfile
    ffmpeg = mac_ff("ffmpeg")
    if not ffmpeg:
        raise MediaUnsupported("the video transcode (AVFoundation in the app, 0x1001f4190) " + MAC_FF_MISSING
                               + "; nothing was sent")
    prof, level = MAC_VIDEO_PROFILES[plan["profile"]]
    vf = (f"scale={plan['width']}:{plan['height']},setsar=1,"
          "pad=ceil(iw/2)*2:ceil(ih/2)*2,fps=30,format=yuv420p")
    args = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", None, "-map", "0:v:0", "-vf", vf,
            "-c:v", "libx264", "-profile:v", prof, "-level:v", level, "-b:v", str(plan["video_bitrate"])]
    a = plan.get("audio")
    if a:
        args += ["-map", "0:a:0", "-c:a", "aac", "-ac", str(a["channels"]), "-ar", str(a["sample_rate"]),
                 "-b:a", str(a["bitrate"])]
    else:
        args += ["-an"]
    args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", "-f", "mp4"]
    with _MacTempMedia(data, name) as path:
        out = tempfile.mktemp(suffix="." + MAC_VIDEO_EXT)
        args[args.index(None)] = path
        try:
            code, _, err = _mac_ff_run(args + [out])
            if code != 0 or not os.path.isfile(out):
                raise MediaUnsupported("the video transcode failed (" + err.decode("utf-8", "replace")[-300:]
                                       + "); nothing was sent")
            with open(out, "rb") as f:
                return f.read()
        finally:
            if os.path.exists(out):
                os.unlink(out)


def mac_thumb_size(w: int, h: int) -> tuple[int, int]:
    """0x100c9c2e4..0x100c9c318: w or h > 500 → QSize(w, h).scaled(500, 500, KeepAspectRatio)
    as the generator's maximumSize, else the natural size; AVAssetImageGenerator then gives
    floor(W·s) × floor(H·s), s = min(mw / W, mh / H) (measured, §15.1: 1280×720 → 499×281)."""
    from fractions import Fraction
    w, h = max(1, int(w)), max(1, int(h))
    if w > MAC_THUMB_MAX or h > MAC_THUMB_MAX:
        rw = MAC_THUMB_MAX * w // h
        mw, mh = (rw, MAC_THUMB_MAX) if rw <= MAC_THUMB_MAX else (MAC_THUMB_MAX, MAC_THUMB_MAX * h // w)
    else:
        mw, mh = w, h
    s = min(Fraction(mw, w), Fraction(mh, h))
    return max(1, int(w * s)), max(1, int(h * s))


def mac_thumb_exif(w: int, h: int) -> bytes:
    """APP1 of the thumbnail (§15.1): Exif, big-endian TIFF, IFD0 holding only the Exif IFD
    pointer (0x8769), Exif IFD = PixelXDimension (0xA002) / PixelYDimension (0xA003), LONG."""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8)
    tiff += struct.pack(">H", 1) + struct.pack(">HHII", 0x8769, 4, 1, 26) + struct.pack(">I", 0)
    tiff += struct.pack(">H", 2) + struct.pack(">HHII", 0xA002, 4, 1, w) + struct.pack(">HHII", 0xA003, 4, 1, h)
    tiff += struct.pack(">I", 0)
    return b"Exif\x00\x00" + tiff


def _mac_jpeg_segments(jpg: bytes) -> tuple[list[bytes], bytes]:
    segs, i = [], 2
    while i + 4 <= len(jpg):
        marker = jpg[i:i + 2]
        if marker == b"\xff\xda":
            return segs, jpg[i:]
        n = struct.unpack(">H", jpg[i + 2:i + 4])[0]
        segs.append(jpg[i:i + 2 + n])
        i += 2 + n
    raise ValueError("JPEG without scan")


def mac_thumb_jpeg(im, hd: bool) -> bytes:
    """Encode like CGImageDestination(kUTTypeJPEG) with no properties (§15.1): APP0 JFIF 1.01
    units 0 density 72, APP1 Exif (mac_thumb_exif), APP2 ICC, SOF0 4:2:0, DHT ×4, DQT ×2 (ImageIO
    tables), DRI = MCUs per row. Pillow / libjpeg writes DQT before SOF, so the segments are put
    into ImageIO's order afterwards; the entropy-coded pixels are libjpeg's."""
    import io
    import zlib
    w, h = im.size
    icc = zlib.decompress(base64.b64decode(_MAC_THUMB_ICC_HD if hd else _MAC_THUMB_ICC_SD))
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", qtables=[list(t) for t in MAC_THUMB_QTABLES], subsampling=2,
                           icc_profile=icc, exif=mac_thumb_exif(w, h), restart_marker_rows=1, optimize=False)
    segs, scan = _mac_jpeg_segments(b.getvalue())
    app0 = [s for s in segs if s[:2] == b"\xff\xe0" and s[4:9] == b"JFIF\x00"]
    if app0:
        a = bytearray(app0[0])
        a[9:11], a[11] = b"\x01\x01", 0
        a[12:16] = struct.pack(">HH", 72, 72)
        segs[segs.index(app0[0])] = bytes(a)
    rank = {b"\xff\xe0": 0, b"\xff\xe1": 1, b"\xff\xe2": 2, b"\xff\xc0": 3, b"\xff\xc4": 4, b"\xff\xdb": 5,
            b"\xff\xdd": 6}
    segs = sorted(segs, key=lambda s: rank.get(s[:2], 7))         # stable: tables keep their order
    return b"\xff\xd8" + b"".join(segs) + scan


def mac_video_thumbnail(data: bytes, name: str, seconds: float) -> bytes:
    """The flow-2 video thumbnail (checkMediaInfo 0x100c9bbd4 → VideoThumbnail 0x1001f6a80,
    §15.1): size = mac_thumb_size of |naturalSize × preferredTransform| (pixel aspect included,
    fcvtzs truncation); time = 1.0 s when the duration is over 1 s, else 0, with the default
    (infinite) tolerance — AVFoundation then takes the key frame nearest to that time; the
    preferred track transform (rotation) is applied; JPEG per mac_thumb_jpeg. Raises
    MediaUnsupported when ffmpeg is missing or no frame comes out (the app would fall back to
    sending a FILE there, 0x100d02eac; this client refuses instead)."""
    import io
    from fractions import Fraction
    from PIL import Image
    ffprobe, ffmpeg = mac_ff("ffprobe"), mac_ff("ffmpeg")
    if not ffprobe or not ffmpeg:
        raise MediaUnsupported("the flow-2 video thumbnail (AVFoundation in the app, 0x1001f6a80) "
                               + MAC_FF_MISSING + "; nothing was sent")
    fail = "the flow-2 video thumbnail could not be made (the app would send the video as a FILE then, 0x100d02eac; " \
           "this client does not): "
    with _MacTempMedia(data, name) as path:
        info = _mac_ffprobe_json(ffprobe, path, "-select_streams", "v:0", "-show_entries",
                                 "stream=width,height,sample_aspect_ratio,start_time:stream_side_data=rotation:"
                                 "format=start_time")
        st = ((info or {}).get("streams") or [None])[0]
        if not st or not st.get("width") or not st.get("height"):
            raise MediaUnsupported(fail + "no video stream; nothing was sent")
        w, h = int(st["width"]), int(st["height"])
        try:
            sn, sd = (int(x) for x in str(st.get("sample_aspect_ratio") or "1:1").split(":"))
        except ValueError:
            sn = sd = 1
        nat_w = int(Fraction(w * sn, sd)) if sn > 0 and sd > 0 else w
        rot = 0
        for sdata in st.get("side_data_list") or []:
            if "rotation" in sdata:
                rot = int(round(float(sdata["rotation"]))) % 360
        disp_w, disp_h = (h, nat_w) if rot in (90, 270) else (nat_w, h)
        out_w, out_h = mac_thumb_size(disp_w, disp_h)
        target = 1.0 if float(seconds) > 1.0 else 0.0
        start = 0.0
        try:
            start = float(((info or {}).get("format") or {}).get("start_time") or 0.0)
        except ValueError:
            pass
        code, out, _ = _mac_ff_run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "packet=pts_time,flags", "-of", "csv=p=0", path])
        keys = []
        for line in out.decode("ascii", "replace").splitlines():
            parts = line.strip().split(",")
            if len(parts) >= 2 and "K" in parts[1]:
                try:
                    keys.append(float(parts[0]) - start)
                except ValueError:
                    pass
        if code != 0 or not keys:
            raise MediaUnsupported(fail + "no key frame found; nothing was sent")
        key = min(sorted(keys), key=lambda t: abs(t - target))
        code, png, err = _mac_ff_run([ffmpeg, "-v", "error", "-nostdin", "-ss", "%.6f" % max(0.0, key - 0.0005),
                                      "-i", path, "-map", "0:v:0", "-frames:v", "1", "-an", "-f", "image2pipe",
                                      "-c:v", "png", "-"])
    if code != 0 or not png:
        raise MediaUnsupported(fail + (err.decode("utf-8", "replace").strip()[-200:] or "ffmpeg failed")
                               + "; nothing was sent")
    im = Image.open(io.BytesIO(png))
    im.load()
    im = im.convert("RGB").resize((out_w, out_h), Image.LANCZOS)
    # Apple's "HDTV" profile for HD sources, "Composite NTSC" otherwise (as AVFoundation attached
    # them to the local samples, §15.1)
    return mac_thumb_jpeg(im, hd=w >= 1280 or h >= 720)


def _header_ci(headers, name: str):
    for k, v in (headers or {}).items():
        if k.lower() == name:
            return v
    return None
