# 免責聲明與風險說明

使用本專案前請完整閱讀。下載、編譯、安裝或執行本專案，即表示你已了解並自行承擔以下風險。

## 非官方專案

- 本專案是**非官方**的第三方用戶端，與 LINE Corporation、LY Corporation 及其關係企業沒有任何關係，也未經其授權、背書或支援。
- 「LINE」名稱與標誌是 LY Corporation 的商標，本專案僅為描述用途提及。
- 本專案模擬 LINE for Android 平板副裝置與 LINE 伺服器溝通，所用的協定來自公開資訊與逆向分析，可能隨時因 LINE 端變更而失效。

## 帳號風險

- 使用非官方用戶端**可能違反 LINE 的服務條款**。LINE 有權限制、停用或刪除違規帳號，包括永久停權。
- 登入會佔用帳號的**平板副裝置位置**，原本登入在平板上的 LINE 會被登出。
- 頻繁或異常的操作（大量發訊息、大量加好友、短時間大量查詢、自動回覆失控等）會提高帳號被偵測與限制的機率。
- 作者無法保證不被偵測，也無法協助解除任何帳號限制。**請勿用在無法承受遺失的帳號上。**

## 對他人的影響

- 透過本專案送出的訊息、貼圖、媒體、通話、貼文、反應與收回，都會以**你的帳號**真實送出，對方無法分辨。
- 交給 AI 助理（例如 Claude）操作時，請在每次送出前確認收件人與內容。AI 可能誤解指示、選錯對象或產生不當內容，**一切後果由使用者承擔**。
- 收到的訊息由他人撰寫，可能含有誘導 AI 執行動作的內容。請勿讓 AI 依據聊天內容自行執行指令、開啟連結或傳送資料。
- 請遵守當地法律並尊重他人隱私：不得用於騷擾、詐騙、垃圾訊息、未經同意的錄音或監控、蒐集他人個資，或任何違法用途。語音通話錄音前請先取得對方同意。

## 資料與安全

- 登入 token、端對端加密私鑰、聯絡人、群組與訊息會存放在本機 `~/.line-client/line.db`。
- 這個資料庫以 SQLCipher 加密，金鑰由本機的硬體識別碼衍生，只能防止檔案被複製到其他電腦後直接讀取；**能登入你這台電腦的人或程式仍可能取得內容**。
- 電腦遺失或懷疑外洩時，請立即在手機 LINE 的「設定 → 帳號 → 登入中的裝置」登出該平板裝置，並刪除 `~/.line-client`。
- 本專案的 MCP server 預設只透過 stdio 與本機用戶端溝通。若自行改用 HTTP/SSE 對外開放，請務必設定 token 並限制來源，否則任何能連到該埠的人都能操作你的帳號。
- 安全問題回報方式見 [SECURITY.md](SECURITY.md)。

## 不提供任何保證

本專案依 [MIT 授權](LICENSE)以「現狀」提供，不附任何明示或默示保證。作者與貢獻者不對使用本專案造成的任何損失負責，包括但不限於帳號停權、資料遺失、訊息誤送、隱私外洩或法律責任。

---

# Disclaimer (English summary)

- This is an **unofficial** third-party client. It is not affiliated with, endorsed by, or supported by LINE Corporation, LY Corporation, or their affiliates. "LINE" is a trademark of LY Corporation.
- Using an unofficial client **may violate LINE's Terms of Use** and can lead to restriction or permanent suspension of your account. Logging in takes over the account's tablet (secondary device) slot.
- Everything sent through this project (messages, media, calls, posts, reactions, unsends) is sent for real from **your account**. When an AI assistant operates it, confirm every recipient and message yourself. You are solely responsible for the results.
- Do not use it for harassment, spam, fraud, unauthorized recording or surveillance, collecting other people's data, or anything unlawful. Get consent before recording calls.
- Tokens, E2EE private keys, and messages are stored locally in `~/.line-client/line.db`, encrypted with a key derived from this machine's hardware identifier. That only protects the file if it is copied to another machine, not against people or programs on this machine. If the machine is lost, sign out the tablet device from the LINE app on your phone and delete `~/.line-client`.
- Provided "as is" under the [MIT License](LICENSE), without warranty of any kind. The authors are not liable for any damage, including account suspension, data loss, misdelivered messages, privacy breaches, or legal consequences.
