"""
Sticker images, as LINE for Android 26.19.0 fetches them for a received sticker message.

Evidence (jadx of the APK):
  - fields: eh8.b.v() → a0.b(STKPKGID, STKVER, STKOPT, STKID, STKHASH, …) (jd13 eh8/b.java:1161-1174).
  - host: conninfo cdn_sticker (f16.q.y(), jd10 f16/q.java:306-309); bundled default
    stickershop.line-scdn.net:443 (assets/default-connection-info/default.json). This client does
    not fetch conninfo, so the default is used.
  - path (f16.q): without STKHASH /products/{v/1000000}/{v/1000}/{v%1000}/{pkg}/android/
    stickers/{id}.png (o(), static) or animation/{id}.png (i()); no query string.
    With STKHASH /stickershop/v2/sticker/{id}/{hash}/android/sticker(_animation).png?v={STKVER}
    (u() / w() / s()).
  - which one the bubble shows (lz5.b, jd10 lz5/b.java:136-148): STKOPT A / AS → animation,
    "", S, P, PS → static; T / CT (text stickers) return "" and are drawn from overlay templates:
    not fetched here. Unknown STKOPT counts as static (n16.t). One size, tablet included.
  - request: GET through Glide → OkHttp (dm2.g, bb0.h.c). Only header from the app is Glide's
    User-Agent = System.getProperty("http.agent") (jd3 ho/l.java:23-39), i.e. Dalvik's; bb0.h adds
    Line/<version> only when no user-agent is present, so it is not sent. No x-line-* header,
    no token. OkHttp then adds Host, Connection: Keep-Alive, Accept-Encoding: gzip.
  - cache: <files>/stickers/{pkg}/{id} and {id}_ani, never fetched again once present
    (f16.f, jd10 f16/f.java:306-330); downloaded on receipt (bj8.a, up to 3 tries). STKHASH is
    only a path segment, not checked.
Here an image is fetched only when the model asks for it (line_get_sticker_image), once.
"""

from __future__ import annotations

import os

from . import config

HOST = "https://stickershop.line-scdn.net"
ANIMATED = {"A", "AS"}
TEXT = {"T", "CT"}
# Dalvik's http.agent: "Dalvik/2.1.0 (Linux; U; Android <release>; <model> Build/<id>)"
BUILD_ID = os.environ.get("LINE_ANDROID_BUILD_ID", "UP1A.231005.007")


def user_agent() -> str:
    return f"Dalvik/2.1.0 (Linux; U; Android {config.OS_VERSION}; {config.MODEL} Build/{BUILD_ID})"


def sticker_url(meta: dict) -> tuple[str, bool]:
    """(url, animated) for the bubble image of a sticker message's contentMetadata."""
    pkg, sid = str(meta.get("STKPKGID") or ""), str(meta.get("STKID") or "")
    if not (pkg.isdigit() and sid.isdigit()):
        raise ValueError("not a sticker message")
    opt = str(meta.get("STKOPT") or "").upper()
    if opt in TEXT:
        raise NotImplementedError("text stickers (STKOPT T / CT) are drawn from templates by the app; "
                                  "there is no image to fetch")
    animated = opt in ANIMATED
    try:
        ver = int(meta.get("STKVER") or 0)
    except ValueError:
        ver = 0
    h = str(meta.get("STKHASH") or "")
    if h:
        name = "sticker_animation" if animated else "sticker"
        return f"{HOST}/stickershop/v2/sticker/{sid}/{h}/android/{name}.png?v={ver}", animated
    folder = "animation" if animated else "stickers"
    return (f"{HOST}/products/{ver // 1000000}/{ver // 1000}/{ver % 1000}/{pkg}/android/"
            f"{folder}/{sid}.png"), animated


def fetch(meta: dict) -> tuple[bytes, bool]:
    import httpx
    url, animated = sticker_url(meta)
    headers = {"User-Agent": user_agent(), "Connection": "Keep-Alive", "Accept-Encoding": "gzip"}
    last = None
    for _ in range(3):                                          # bj8.a: up to 3 tries
        try:
            with httpx.Client(http2=True, timeout=30, headers=headers) as c:
                r = c.get(url)
            if r.status_code == 200 and r.content:
                return r.content, animated
            last = f"HTTP {r.status_code}"
            if r.status_code in (403, 404):
                break
        except httpx.HTTPError as e:
            last = type(e).__name__
    raise LookupError(f"sticker image not available ({last})")
