"""Terminal QR rendering shared by the Chrome login page and the native QR login script."""

from __future__ import annotations

import io

import qrcode


def render_qr_text(data: str, theme: str = "dark") -> str:
    """QR code as Unicode half-block characters (2 modules per character row).

    On a dark terminal the block characters are light, so they act as the white
    background (invert=True); on a light terminal it is the other way round.
    """
    q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
    q.add_data(data)
    buf = io.StringIO()
    q.print_ascii(out=buf, invert=(theme != "light"))
    return buf.getvalue().rstrip("\n")
