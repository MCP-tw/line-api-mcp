"""
Browser-based QR login for interactive use (e.g. from the MCP server).

LoginSession runs QRLogin in a background thread and serves a small local page
(127.0.0.1, random port, random path token) that shows the current QR code, the
PIN to type on the phone, and the result. The page polls a JSON status endpoint.

LINE's QR login has no password: the user scans the QR with the LINE app on their
phone, then (only when no valid login certificate is cached) types the PIN shown
on the page into the phone.
"""

from __future__ import annotations

import base64
import io
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import qrcode

from .qr_login import QRLogin

# How long the page keeps being served after the flow ends.
LINGER_SECONDS = 120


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


class LoginSession:
    def __init__(self, signer, on_success=None):
        self.signer = signer
        self.on_success = on_success
        self.token = secrets.token_urlsafe(16)
        self.state = "starting"          # starting | waiting_scan | waiting_pin | logging_in | done | failed
        self.qr_png_b64: str | None = None
        self.qr_url: str | None = None
        self.qr_attempt = 0
        self.pin: str | None = None
        self.message = "準備中…"
        self.result: dict | None = None
        self.started_at = time.time()
        self._server: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()

    # ── public ──

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/{self.token}/"

    @property
    def active(self) -> bool:
        return self.state not in ("done", "failed")

    def start(self, open_browser: bool = True) -> str:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        threading.Thread(target=self._run, daemon=True).start()
        if open_browser:
            try:
                webbrowser.open(self.url)
            except Exception:
                pass
        return self.url

    def qr_text(self, theme: str = "dark") -> str | None:
        """Current QR as Unicode half blocks for a terminal (theme: background of the terminal)."""
        with self._lock:
            url = self.qr_url if self.state == "waiting_scan" else None
        return render_qr_text(url, theme) if url else None

    def status(self) -> dict:
        with self._lock:
            out = {"state": self.state, "message": self.message, "url": self.url if self._server else None}
            if self.state == "waiting_scan":
                out["qr_attempt"] = self.qr_attempt
            if self.pin and self.state == "waiting_pin":
                out["pin"] = self.pin
            if self.result:
                out["result"] = self.result
            return out

    # ── login flow ──

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def _on_qr(self, url: str):
        buf = io.BytesIO()
        qrcode.make(url, box_size=8, border=2).save(buf, format="PNG")
        with self._lock:
            self.qr_url = url
            self.qr_attempt += 1
            self.qr_png_b64 = base64.b64encode(buf.getvalue()).decode()
            self.pin = None
            self.state = "waiting_scan"
            self.message = "請用手機 LINE 掃描 QR code"

    def _on_pin(self, pin: str):
        self._set(pin=pin, state="waiting_pin",
                  message="已掃描，請在手機 LINE 輸入 PIN")

    def _on_status(self, msg: str):
        if msg.startswith("QR scanned") or msg.startswith("Certificate verified") or msg.startswith("PIN verified"):
            self._set(state="logging_in", message="登入中…")

    def _run(self):
        try:
            res = QRLogin(self.signer).run(on_qr=self._on_qr, on_pin=self._on_pin, on_status=self._on_status)
            if not res:
                self._set(state="failed", message="QR code 已過期或登入被取消。")
            else:
                result = {"mid": res.mid, "e2ee_keys": len(res.e2ee_key_ids)}
                self._set(state="done", result=result, qr_png_b64=None, pin=None,
                          message="已登入")
                if self.on_success:
                    self.on_success(res)
        except Exception as e:
            self._set(state="failed", message=f"登入發生錯誤：{e}")
        finally:
            threading.Timer(LINGER_SECONDS, self.shutdown).start()

    def shutdown(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass

    # ── HTTP ──

    def _handler(self):
        session = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep stdout/stderr clean
                pass

            def _send(self, code, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                base = f"/{session.token}/"
                if self.path == base:
                    self._send(200, PAGE.encode(), "text/html; charset=utf-8")
                elif self.path == base + "status":
                    st = session.status()
                    with session._lock:
                        st["qr"] = session.qr_png_b64 if session.state == "waiting_scan" else None
                    self._send(200, json.dumps(st).encode(), "application/json")
                else:
                    self._send(404, b"not found", "text/plain")

        return Handler


PAGE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LINE 登入</title>
<script src="https://cdn.tailwindcss.com/3.4.16"></script>
<script>
tailwind.config = {
  theme: { extend: {
    colors: { line: { DEFAULT: "#06C755", dark: "#05a948" } },
    fontFamily: { sans: ['-apple-system','BlinkMacSystemFont','"PingFang TC"','"Noto Sans TC"','"Segoe UI"','sans-serif'],
                  mono: ['ui-monospace','SFMono-Regular','Menlo','monospace'] },
  } }
}
</script>
<style>
  @keyframes enter { from { opacity: 0; transform: translateY(6px) } to { opacity: 1; transform: none } }
  @keyframes leave { to { opacity: 0; transform: translateY(-4px) } }
  @keyframes digit { from { opacity: 0; transform: translateY(10px) } to { opacity: 1; transform: none } }
  @keyframes draw  { to { stroke-dashoffset: 0 } }
  @keyframes drain { from { transform: scaleX(1) } to { transform: scaleX(0) } }
  .enter { animation: enter .32s cubic-bezier(.2,.7,.2,1) both }
  .leave { animation: leave .18s ease-in both }
  .digit { animation: digit .36s cubic-bezier(.2,.7,.2,1) both }
  .draw  { stroke-dasharray: 48; stroke-dashoffset: 48; animation: draw .5s .15s ease-out forwards }
  .drain { transform-origin: left; animation: drain linear forwards }
  .step-dot { transition: background-color .3s, border-color .3s, color .3s }
  .step-bar { transition: transform .4s cubic-bezier(.2,.7,.2,1); transform-origin: left }
  @media (prefers-reduced-motion: reduce) {
    .enter, .leave, .digit, .drain { animation: none !important }
    .draw { animation: none !important; stroke-dashoffset: 0 }
    .step-dot, .step-bar { transition: none !important }
  }
</style>
</head>
<body class="min-h-screen bg-stone-100 text-stone-900 antialiased dark:bg-stone-950 dark:text-stone-100 font-sans">
<main class="mx-auto flex min-h-screen max-w-md flex-col justify-center px-4 py-10">

  <div class="mb-5 flex items-center justify-between px-1">
    <div class="flex items-center gap-2.5">
      <span class="inline-block h-2.5 w-2.5 rounded-full bg-line"></span>
      <h1 class="text-[15px] font-semibold tracking-tight">LINE 登入</h1>
    </div>
    <span class="rounded-md border border-stone-300 px-2 py-0.5 font-mono text-[11px] text-stone-500 dark:border-stone-700 dark:text-stone-400">本機 · 127.0.0.1</span>
  </div>

  <section class="overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-sm dark:border-stone-800 dark:bg-stone-900">
    <ol id="steps" class="grid grid-cols-3 border-b border-stone-200 text-[12px] dark:border-stone-800">
      <li data-step="0" class="relative px-4 py-3"><span class="step-label">1 · 掃描</span><span class="step-bar absolute inset-x-0 bottom-0 h-0.5 scale-x-0 bg-line"></span></li>
      <li data-step="1" class="relative px-4 py-3"><span class="step-label">2 · 驗證</span><span class="step-bar absolute inset-x-0 bottom-0 h-0.5 scale-x-0 bg-line"></span></li>
      <li data-step="2" class="relative px-4 py-3"><span class="step-label">3 · 完成</span><span class="step-bar absolute inset-x-0 bottom-0 h-0.5 scale-x-0 bg-line"></span></li>
    </ol>

    <div id="panel" class="grid min-h-[380px] place-items-center px-6 py-8"></div>
  </section>

  <p class="mt-4 px-1 text-[12px] leading-relaxed text-stone-500 dark:text-stone-400">
    這個頁面只在你的電腦上提供，登入結束約 2 分鐘後自動關閉。登入資料存在 <span class="font-mono">~/.line-client/</span>。
  </p>
</main>

<template id="t-starting">
  <div class="flex flex-col items-center gap-4">
    <div class="h-[236px] w-[236px] animate-pulse rounded-xl bg-stone-100 dark:bg-stone-800"></div>
    <p class="text-sm text-stone-500 dark:text-stone-400">正在產生 QR code…</p>
  </div>
</template>

<template id="t-waiting_scan">
  <div class="flex flex-col items-center">
    <div class="rounded-xl border border-stone-200 bg-white p-3 dark:border-stone-700">
      <img data-qr alt="LINE 登入 QR code" class="h-[212px] w-[212px] [image-rendering:pixelated]">
    </div>
    <p class="mt-5 text-[15px] font-medium">用手機 LINE 掃描</p>
    <p class="mt-1 text-center text-sm text-stone-500 dark:text-stone-400">LINE → 主頁右上角的掃描圖示 → 對準這個 QR code</p>
    <p data-refreshed class="mt-3 hidden rounded-md bg-stone-100 px-2 py-1 text-[12px] text-stone-600 dark:bg-stone-800 dark:text-stone-300">QR code 已更新</p>
  </div>
</template>

<template id="t-waiting_pin">
  <div class="flex w-full flex-col items-center">
    <p class="text-[15px] font-medium">在手機 LINE 輸入這組 PIN</p>
    <p class="mt-1 text-sm text-stone-500 dark:text-stone-400">QR 已掃描，請在一分鐘內完成</p>
    <div data-pin class="mt-6 flex gap-2"></div>
    <div class="mt-7 h-1 w-48 overflow-hidden rounded-full bg-stone-100 dark:bg-stone-800">
      <div data-timer class="drain h-full bg-stone-400 dark:bg-stone-500"></div>
    </div>
  </div>
</template>

<template id="t-logging_in">
  <div class="flex flex-col items-center gap-4">
    <svg class="h-7 w-7 animate-spin text-stone-400" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="9" stroke="currentColor" stroke-opacity=".25" stroke-width="2.5"/>
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/>
    </svg>
    <p class="text-sm text-stone-500 dark:text-stone-400">驗證完成，正在登入並同步加密金鑰…</p>
  </div>
</template>

<template id="t-done">
  <div class="flex flex-col items-center">
    <svg class="h-16 w-16 text-line" viewBox="0 0 48 48" fill="none" aria-hidden="true">
      <circle cx="24" cy="24" r="22" stroke="currentColor" stroke-opacity=".2" stroke-width="2"/>
      <path class="draw" d="M15 24.5l6 6 12-13" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>
    <p class="mt-5 text-[15px] font-medium">已登入</p>
    <p data-detail class="mt-1 text-center text-sm text-stone-500 dark:text-stone-400"></p>
    <p class="mt-4 text-sm text-stone-500 dark:text-stone-400">可以關閉這個頁面，回到 Claude 繼續。</p>
  </div>
</template>

<template id="t-failed">
  <div class="flex max-w-xs flex-col items-center text-center">
    <div class="grid h-12 w-12 place-items-center rounded-full bg-red-50 text-red-600 dark:bg-red-950/50 dark:text-red-400">
      <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 7v6m0 4h.01" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>
    </div>
    <p class="mt-4 text-[15px] font-medium">登入沒有完成</p>
    <p data-detail class="mt-1 text-sm text-stone-500 dark:text-stone-400"></p>
    <p class="mt-4 text-sm text-stone-500 dark:text-stone-400">回到 Claude 請它重新開始登入。</p>
  </div>
</template>

<script>
const STEP = { starting: 0, waiting_scan: 0, waiting_pin: 1, logging_in: 1, done: 2, failed: -1 };
const PIN_SECONDS = 60;
const panel = document.getElementById("panel");
let shown = null, shownQr = null, pinSeenAt = null;

function setSteps(state) {
  const cur = STEP[state];
  document.querySelectorAll("#steps li").forEach(li => {
    const i = Number(li.dataset.step), label = li.querySelector(".step-label"), bar = li.querySelector(".step-bar");
    const done = cur > i || state === "done", active = cur === i && state !== "done";
    label.className = "step-label step-dot " + (active ? "font-medium text-stone-900 dark:text-stone-100"
                    : done ? "text-stone-500 dark:text-stone-400" : "text-stone-400 dark:text-stone-600");
    bar.style.transform = (active || done) ? "scaleX(1)" : "scaleX(0)";
    bar.style.opacity = done && !active ? ".35" : "1";
  });
}

function swap(node) {
  const old = panel.firstElementChild;
  const put = () => { panel.replaceChildren(node); node.classList.add("enter"); };
  if (!old || matchMedia("(prefers-reduced-motion: reduce)").matches) return put();
  let done = false;
  const once = () => { if (!done) { done = true; put(); } };
  old.classList.add("leave");
  old.addEventListener("animationend", e => { if (e.target === old) once(); });
  setTimeout(once, 260);   // background tabs may never fire animationend
}

function render(s) {
  setSteps(s.state);
  if (s.state === shown) {                     // same screen: only update the QR in place
    if (s.state === "waiting_scan" && s.qr && s.qr !== shownQr) {
      const img = panel.querySelector("[data-qr]");
      if (img) { img.src = "data:image/png;base64," + s.qr; img.parentElement.classList.remove("enter"); void img.offsetWidth; img.parentElement.classList.add("enter"); }
      const r = panel.querySelector("[data-refreshed]"); if (r && s.qr_attempt > 1) r.classList.remove("hidden");
      shownQr = s.qr;
    }
    return;
  }
  const node = document.getElementById("t-" + s.state).content.firstElementChild.cloneNode(true);
  if (s.state === "waiting_scan") {
    node.querySelector("[data-qr]").src = "data:image/png;base64," + s.qr; shownQr = s.qr;
    if (s.qr_attempt > 1) node.querySelector("[data-refreshed]").classList.remove("hidden");
  }
  if (s.state === "waiting_pin") {
    pinSeenAt = pinSeenAt || Date.now();
    const box = node.querySelector("[data-pin]");
    [...String(s.pin || "")].forEach((d, i) => {
      const el = document.createElement("span");
      el.className = "digit grid h-14 w-11 place-items-center rounded-lg border border-stone-200 bg-stone-50 font-mono text-2xl font-semibold tabular-nums dark:border-stone-700 dark:bg-stone-800";
      el.style.animationDelay = (60 * i) + "ms"; el.textContent = d; box.appendChild(el);
    });
    const left = Math.max(0, PIN_SECONDS - (Date.now() - pinSeenAt) / 1000);
    const t = node.querySelector("[data-timer]"); t.style.animationDuration = left + "s";
  }
  if (s.state === "done") node.querySelector("[data-detail]").textContent =
    s.result ? `已同步 ${s.result.e2ee_keys} 把加密金鑰（Letter Sealing）` : "";
  if (s.state === "failed") node.querySelector("[data-detail]").textContent = s.message || "";
  shown = s.state; swap(node);
}

async function tick() {
  try {
    const r = await fetch("status", { cache: "no-store" });
    if (!r.ok) throw new Error();
    const s = await r.json();
    render(s);
    if (s.state === "done" || s.state === "failed") return;
  } catch {
    render({ state: "failed", message: "登入頁已關閉或連線中斷。" });
    return;
  }
  setTimeout(tick, 1000);
}
render({ state: "starting" });
tick();
</script>
</body>
</html>
"""
