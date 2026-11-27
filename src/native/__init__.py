"""
Native LINE for Mac (DESKTOPMAC) client — Thrift Compact on legy.line-apps.com.

Separate from the Chrome-extension client (src/chrome_client.py); shares no state with it
(tokens in ~/.line-client/native_tokens.json, keys in native_e2ee_keys.json).
"""

from .qr_login import NativeLoginResult, NativeQRLogin
from .transport import NativeError, NativeTransport

__all__ = ["NativeQRLogin", "NativeLoginResult", "NativeTransport", "NativeError"]
