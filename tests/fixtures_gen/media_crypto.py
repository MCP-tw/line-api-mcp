import base64
import hashlib

from _out import write

from src.native import media

KM = base64.b64encode(bytes(range(32))).decode()


def case(name: str, data: bytes, is_video: bool) -> dict:
    blob = media.encrypt_media(data, KM, is_video)
    assert media.decrypt_media(blob, KM, is_video) == data
    out = {"name": name, "km": KM, "is_video": is_video, "size": len(data),
           "data_sha256": hashlib.sha256(data).hexdigest(), "blob_sha256": hashlib.sha256(blob).hexdigest(),
           "blob_head_hex": blob[:48].hex(), "tag_hex": blob[-32:].hex(),
           "chunk_hashes_sha256": hashlib.sha256(media.CHUNK and b"".join(
               hashlib.sha256(blob[:-32][i:i + media.CHUNK]).digest()
               for i in range(0, len(blob) - 32, media.CHUNK))).hexdigest()}
    if len(data) <= 64:
        out["data_hex"] = data.hex()
        out["blob_hex"] = blob.hex()
    return out


def errors() -> list:
    blob = bytearray(media.encrypt_media(b"payload", KM))
    blob[0] ^= 1
    out = []
    for name, data in [("tampered", bytes(blob)), ("short", b"\x00" * 31)]:
        try:
            media.decrypt_media(data, KM)
            out.append({"name": name, "hex": data.hex(), "error": None})
        except ValueError as e:
            out.append({"name": name, "hex": data.hex(), "error": str(e)})
    return out


def pattern(n: int) -> bytes:
    return bytes((i * 7 + 3) % 251 for i in range(n))


if __name__ == "__main__":
    write("media_crypto.json", {
        "chunk": media.CHUNK,
        "cases": [case("empty", b"", False), case("text", "影像 bytes".encode(), False),
                  case("image", pattern(70001), False), case("video_one_chunk", pattern(1000), True),
                  case("video_multi_chunk", pattern(media.CHUNK * 2 + 12345), True),
                  case("video_exact_chunk", pattern(media.CHUNK), True)],
        "errors": errors(),
    })
