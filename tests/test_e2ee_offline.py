"""Offline E2EE test: real LTSM WASM, fake LINE server. No network, no token."""
import sys, json, base64, copy
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
import _isolate  # noqa: E402,F401  (temp HOME; fails if ~/.line-client changes)
from src.chrome.hmac import HmacSigner, LtsmError
from src.chrome import e2ee as M

signer = HmacSigner(mode="server")
print("signer version:", signer.ltsm("version"))

# Real-format gateway mids (already public in the repo history, examples/bruteforce_kdf_v2.py at aa75160); LTSM decrypts these for the V2 AAD.
ME, PEER = "UcTdsMFJRMskw7TeUtEsGPnO9Rw1nNVK0dE1TtONcbvE", "UcA8EW5NVl0Eb4ESpY2Uy9LimzvDzNxGUcLbYueauUww"
OTHER, GROUP = "U"+"c"*32, "C"+"d"*32

# Each "device" is a curve key; stand-ins for real E2EEKeys (only V1 works with these).
keys = {m: signer.ltsm("curve_generate") for m in (ME, PEER, OTHER)}
pub = {m: signer.ltsm("key_public", key=h) for m, h in keys.items()}
KEYID = {ME: 101, PEER: 202, OTHER: 303}

class FakeServer:
    def __init__(self): self.group_sk = None; self.calls = []
    def __call__(self, ep, params):
        self.calls.append(ep)
        if ep == "getE2EEPublicKey":
            mid, _, kid = params; assert KEYID[mid] == kid, (mid, kid)
            return {"keyId": kid, "keyData": pub[mid], "createdTime": "1"}
        if ep == "negotiateE2EEPublicKey":
            return {"publicKey": {"keyId": KEYID[params[0]], "keyData": pub[params[0]]}, "allowedTypes": [0, 15], "specVersion": 1}
        if ep == "getLastE2EEPublicKeys":
            return {m: {"keyId": KEYID[m], "keyData": pub[m]} for m in (ME, PEER, OTHER)}
        if ep == "getLastE2EEGroupSharedKey":
            if not self.group_sk:
                class E(Exception): pass
                e = E("not found"); e.data = {"code": 5}; raise e
            return self.group_sk[ME]
        if ep == "getE2EEGroupSharedKey":
            return self.group_sk[ME]
        if ep == "registerE2EEGroupKey":
            _, chat, mids, kids, wrapped = params
            self.group_sk = {m: {"keyVersion": 1, "groupKeyId": 7, "creator": ME, "creatorKeyId": KEYID[ME],
                                 "receiver": m, "receiverKeyId": k, "encryptedSharedKey": w,
                                 "allowedTypes": [0, 15], "specVersion": 1}
                             for m, k, w in zip(mids, kids, wrapped)}
            return self.group_sk[ME]
        raise AssertionError(ep)

def make_manager(mid, server):
    class FakeClient: pass
    c = FakeClient(); c._hmac = signer; c.mid = mid; c._call = server
    mgr = M.E2EEManager.__new__(M.E2EEManager)
    mgr.client, mgr.signer, mgr.my_mid, mgr.sequence_number = c, signer, mid, 0
    mgr._my_keys = {KEYID[mid]: keys[mid]}
    mgr._public_keys, mgr._group_keys, mgr._channels, mgr._negotiation = {}, {}, {}, {}
    return mgr

server = FakeServer()
me, peer = make_manager(ME, server), make_manager(PEER, server)

# 1:1
msg = {"from": ME, "to": PEER, "toType": 0, "id": "local-1", "text": "哈囉 E2EE ✓", "contentType": 0, "contentMetadata": {}}
enc = me.encrypt_message(copy.deepcopy(msg))
assert "text" not in enc and len(enc["chunks"]) == 5 and enc["contentMetadata"]["e2eeVersion"] == "1"
assert int.from_bytes(base64.b64decode(enc["chunks"][3]), "big") == 101
dec_peer = peer.decrypt_message(enc); dec_me = me.decrypt_message(enc)
assert dec_peer["text"] == msg["text"] == dec_me["text"], (dec_peer, dec_me)
print("1:1 V1 round-trip OK (receiver and sender side)")

# group: no key yet -> register, then members decrypt
gmsg = {"from": ME, "to": GROUP, "toType": 2, "id": "local-2", "text": "group hi", "contentType": 0,
        "contentMetadata": {"REPLACE": json.dumps({"sticon": {}})}}
genc = me.encrypt_message(copy.deepcopy(gmsg))
assert "registerE2EEGroupKey" in server.calls
assert int.from_bytes(base64.b64decode(genc["chunks"][4]), "big") == 7 and "REPLACE" not in genc["contentMetadata"]
other = make_manager(OTHER, server)
server.group_sk[ME], saved = server.group_sk[OTHER], server.group_sk[ME]  # OTHER fetches its own wrapped copy
gdec = other.decrypt_message(genc)
server.group_sk[ME] = saved
assert gdec["text"] == "group hi" and json.loads(gdec["contentMetadata"]["REPLACE"]) == {"sticon": {}}, gdec
print("group V1 register + round-trip OK")

# plaintext chat: negotiate error -> message untouched
class Plain(FakeServer):
    def __call__(self, ep, params):
        e = Exception("x"); e.data = {"code": 81}; raise e
p = make_manager(ME, Plain())
assert p.encrypt_message(copy.deepcopy(msg)) == msg
print("non-E2EE chat passes through unchanged")

# 1:1 V2 (LINE default)
me2, peer2 = make_manager(ME, server), make_manager(PEER, server)
me2._negotiation[PEER] = {"specVersion": 2, "allowedTypes": [0]}
me2._add_public_key(PEER, {"keyId": KEYID[PEER], "keyData": pub[PEER]}, [0], 2)
enc2 = me2.encrypt_message(copy.deepcopy(msg))
assert enc2["contentMetadata"]["e2eeVersion"] == "2" and len(base64.b64decode(enc2["chunks"][0])) == 16 and len(base64.b64decode(enc2["chunks"][2])) == 12
assert peer2.decrypt_message(enc2)["text"] == msg["text"] and me2.decrypt_message(enc2)["text"] == msg["text"]
enc3 = me2.encrypt_message(copy.deepcopy(msg))
assert enc3["chunks"][2] != enc2["chunks"][2]  # nonce advances with sequenceNumber
tampered = copy.deepcopy(enc2); tampered["contentType"] = 15
assert "_e2eeError" in peer2.decrypt_messages([tampered])[0]
print("1:1 V2 round-trip OK (sender + receiver), nonce advances, tamper detected")

# control chars in plaintext (3.7.2 tolerates them)
msg_nl = {**msg, "text": "line1\nline2\ttab"}
assert peer2.decrypt_message(me2.encrypt_message(copy.deepcopy(msg_nl)))["text"] == msg_nl["text"]
print("newline/tab text round-trip OK")

# login errorCode is a string enum
try:
    M.unwrap_login_key_chain(signer, keys[ME], {"keyId": 1, "errorCode": "SUCCESS", "publicKey": pub[PEER], "encryptedKeyChain": base64.b64encode(b"x"*40).decode()})
except M.E2EEError as e:
    raise AssertionError(f"SUCCESS rejected: {e}")
except Exception as e:
    print("errorCode SUCCESS accepted (unwrap of fake chain fails later as expected):", type(e).__name__)

# client: TalkException arrives as HTTP 400 + JSON -> APIError, and send retry table
import src.chrome.client as CC
class Resp:
    def __init__(self, status, body): self.status_code, self._b = status, body
    def json(self): return self._b
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError("HTTPError")
c = CC.LineChromeClient.__new__(CC.LineChromeClient)
c.auth_token, c._hmac, c.mid, c.profile, c._msg_seq = "t", signer, ME, {}, 0
class Sess:
    def __init__(self, seq): self.seq, self.sent = seq, []
    def post(self, url, data, headers, timeout):
        self.sent.append(json.loads(data)); return self.seq.pop(0)
c._session = Sess([Resp(400, {"code": 10051, "message": "RESPONSE_ERROR", "data": {"name": "TalkException", "code": 82}})])
try: c._call("sendMessage", []); raise AssertionError("no error")
except CC.APIError as e: assert e.data["code"] == 82
print("HTTP 400 TalkException -> APIError OK")

c.e2ee = me2
c._session = Sess([Resp(400, {"code": 10051, "data": {"code": 98}}), Resp(200, {"code": 0, "message": "OK", "data": {"id": "1"}})])
assert c.send_message(PEER, "plain please")["id"] == "1"
first, second = c._session.sent
assert first[1].get("chunks") and "text" not in first[1] and second[1]["text"] == "plain please" and first[0] == second[0]
print("send retry: 98 E2EE_RETRY_PLAIN -> resend plaintext with same reqSeq OK")

print("ALL OFFLINE TESTS PASSED")
