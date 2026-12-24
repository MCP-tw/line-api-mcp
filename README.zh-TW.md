# line-mcp

[English](README.md) | 繁體中文

以 LINE for Android 平板副裝置身分運作的 LINE 用戶端與 MCP server，用 Rust 實作。讓 Claude 等 MCP 用戶端能讀寫你的 LINE：聊天、貼圖、媒體、記事本、公告、貼文、相簿、位置訊息與語音通話。

> **非官方專案，使用前請先閱讀 [DISCLAIMER.zh-TW.md](DISCLAIMER.zh-TW.md)。** 使用非官方用戶端可能違反 LINE 服務條款並導致帳號被停權，所有操作都會以你的帳號真實送出。安全問題請依 [SECURITY.zh-TW.md](SECURITY.zh-TW.md) 私下回報。

## 安裝

### Claude Desktop

從 [Releases](https://github.com/MCP-tw/line-mcp/releases) 下載對應平台的 `.mcpb`，用 Claude Desktop 開啟即可安裝。

| 平台 | 檔案 |
|---|---|
| macOS Apple Silicon | `line-mcp-<version>-macos-arm64.mcpb` |
| macOS Intel | `line-mcp-<version>-macos-x86_64.mcpb` |
| Windows x64 | `line-mcp-<version>-windows-x64.mcpb` |
| Linux x64 | `line-mcp-<version>-linux-x64.mcpb`（影片僅支援 H.264） |

### Claude Code

```sh
cargo build --release -p line-mcp
claude mcp add line -- /path/to/target/release/line-mcp
```

### 登入

請 Claude 呼叫 `line_login`，用手機 LINE 掃描 QR code；出現 PIN 碼時在手機上輸入。登入會佔用帳號的平板副裝置位置。

## 結構

```
Cargo.toml        workspace
crates/
  line-core/      Thrift compact 與 binary、pacing、錯誤型別
  line-store/     SQLCipher 加密的本機資料庫
  line-android/   Android 平板用戶端
  line-sdk/       給程式呼叫的高階 API
  line-mcp/       MCP server，只呼叫 line-sdk
fixtures/         Python 版產生的對照資料，產生腳本在 python 分支 tests/fixtures_gen/
packaging/        .mcpb 套件素材
```

Python 版保留在 `python` 分支。

## 建置與測試

```sh
cargo build --release -p line-mcp
cargo test
```

推播需要在編譯時提供 LINE 的 Firebase API 金鑰：把 `LINE_FIREBASE_API_KEY` 設成 LINE APK 裡 `google_api_key` 字串的值，可用環境變數，或寫在不進 git 的 `.cargo/config.toml` 的 `[env]`。沒設定時其他功能照常，也不會連線到 Google。

所有執行中的程式共用一條 LINE 連線，同時只有一個持有。跟 App 一樣，閒置隨機 3～10 分鐘後進入背景，再過 30 秒斷線，下次使用工具時重新連線。有訂閱時會保持連線。斷線期間跟 App 一樣透過 Google（FCM）等推播，收到就在背景連線 30 秒並同步；要推播哪些內容由 LINE 決定。設 `LINE_ANDROID_FCM=0` 可關閉。

不需要 ffmpeg 或其他外部程式：影片在 macOS 用 AVFoundation、Windows 用 Media Foundation、Linux 用內建的 OpenH264 與 FDK AAC 處理。

CI 在 Linux 跑 fmt、clippy 與測試；macOS 與 Windows 只在平台相關程式碼變動或手動觸發時才跑。`.mcpb` 套件由 Release workflow 手動觸發產生。

## 授權

[MIT](LICENSE)。內含的第三方元件授權見 [packaging/THIRD_PARTY_NOTICES.txt](packaging/THIRD_PARTY_NOTICES.txt)。

「LINE」是 LY Corporation 的商標，本專案與 LY Corporation 無關。
