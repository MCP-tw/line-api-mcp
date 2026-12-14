"""
LINE for Android 26.19.0 in tablet mode (ANDROIDSECONDARY) — the native Thrift Compact client of
src/native with the Android app's identity, login values and calls (see config.py, client.py).

State lives in ~/.line-client/android_* and is separate from the Mac and Chrome clients.
"""

from .client import AndroidClient
from .config import ANDROID_TABLET

__all__ = ["AndroidClient", "ANDROID_TABLET"]
