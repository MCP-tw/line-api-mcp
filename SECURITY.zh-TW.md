# 安全政策

[English](SECURITY.md) | 繁體中文

## 回報安全問題

發現可能洩漏 token、端對端加密金鑰或訊息內容，或讓他人操作帳號的問題時，**請不要開公開 issue**。

請透過 GitHub 的 [Private vulnerability reporting](https://github.com/MCP-tw/line-api-mcp/security/advisories/new) 私下回報，並附上：

- 受影響的版本與平台（macOS arm64 / x86_64、Windows x64）
- 重現步驟
- 可能的影響

回報內容請勿附上真實的 token、金鑰、帳號 ID 或聊天內容。

## 支援的版本

只有最新的 release 會收到安全修正。

## 本機資料

| 項目 | 位置 | 保護方式 |
|---|---|---|
| 登入 token、端對端加密私鑰、聯絡人、群組、訊息、貼圖描述 | `~/.line-client/line.db` | SQLCipher 加密，金鑰以 HKDF-SHA256 從本機硬體識別碼衍生；檔案權限 0600，資料夾 0700 |
| 下載的媒體 | `~/Downloads/LINE/`，可用 `LINE_DOWNLOAD_DIR` 變更 | 一般檔案，不加密 |

硬體識別碼：macOS 是 IOPlatformUUID，Windows 是 MachineGuid。加密只能防止資料庫檔案被複製到其他電腦後讀取，無法防範在同一台電腦上執行的程式。

## 撤銷存取

1. 手機 LINE →「設定 → 帳號 → 登入中的裝置」→ 登出對應的平板裝置。
2. 刪除 `~/.line-client`。

詳細風險說明見 [DISCLAIMER.zh-TW.md](DISCLAIMER.zh-TW.md)。
