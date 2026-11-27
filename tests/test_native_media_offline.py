"""Native media offline: crypto identical to the Chrome client's (already verified live), OBS
paths, and the V2 send flow (encrypted upload → x-obs-oid → E2EE sendMessage) against fakes."""
import base64
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.chrome_client import LineChromeClient  # noqa: E402  (read-only reference)
from src.native import media as NM  # noqa: E402


def test_crypto_matches_chrome_client():
    km = base64.b64encode(os.urandom(32)).decode()
    data = os.urandom(300_000)
    for video in (False, True):
        ours = NM.encrypt_media(data, km, video)
        theirs, _ = LineChromeClient.encrypt_media(data, km, video)
        assert ours == theirs
        assert NM.decrypt_media(ours, km, video) == data == LineChromeClient.decrypt_media(theirs, km, video)
    assert NM.talk_meta("123") == LineChromeClient.talk_meta("123")


def test_paths():
    v1 = {"id": "42", "contentType": 1, "contentMetadata": {}}
    assert NM.media_path(v1) == "/r/talk/m/42" and NM.media_path(v1, True) == "/r/talk/m/42/preview"
    v2 = {"id": "42", "contentType": 1, "contentMetadata": {"e2eeVersion": "2", "ENC_KM": "x", "SID": "emi", "OID": "abc"}}
    assert NM.media_path(v2) == "/r/talk/emi/abc" and NM.media_path(v2, True) == "/r/talk/emi/abc__ud-preview"


class FakeResp:
    def __init__(self, status=200, headers=None, content=b""):
        self.status_code, self.headers, self.content = status, headers or {}, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHTTP:
    def __init__(self):
        self.reqs = []

    def request(self, method, url, headers=None, content=None, timeout=None):
        self.reqs.append((method, url, dict(headers), content))
        return FakeResp(201, {"x-obs-oid": "OID123"})


class FakeE2EE:
    def negotiate(self, chat):
        return {"specVersion": 2, "allowedTypes": [0, 1, 14, 15]}


class FakeClient:
    def __init__(self):
        self.e2ee, self.sent = FakeE2EE(), []

    def acquire_encrypted_access_token(self, ft):
        return "\x1eENC-TOKEN\x1f"

    def determine_media_message_flow(self, chat):
        return {"flowMap": {"1": 2, "14": 2}, "cacheTtlMillis": 60000}

    def send_message(self, to, text, content_type=0, metadata=None, _plain=False):
        self.sent.append((to, content_type, dict(metadata), _plain))
        return {"id": "999", "contentMetadata": metadata}


def test_v2_send_flow():
    c, http = FakeClient(), FakeHTTP()
    m = NM.NativeMedia(c, http=http)
    res = m.send("u" + "b" * 32, b"hello file", "a.txt")
    assert res["flow"] == 2 and res["content_type"] == 14
    method, url, headers, body = http.reqs[0]
    assert method == "POST" and "/r/talk/emf/reqid-" in url and headers["x-line-access"] == "ENC-TOKEN"
    assert headers["x-line-application"].startswith("DESKTOPMAC\t")
    to, ct, meta, plain = c.sent[0]
    assert meta["OID"] == "OID123" and meta["SID"] == "emf" and not plain
    assert NM.decrypt_media(body, meta["ENC_KM"]) == b"hello file"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("✓", name)
    print("all native media offline tests passed")
