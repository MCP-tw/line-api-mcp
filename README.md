# line-mcp

以 LINE for Android（平板副裝置）身分運作的 LINE 用戶端與 MCP server，Rust 實作。

Python 版保留在 `python` 分支。

> **非官方專案，使用前請先閱讀 [DISCLAIMER.md](DISCLAIMER.md)。** 使用非官方用戶端可能違反 LINE 服務條款並導致帳號被停權，所有操作都會以你的帳號真實送出。安全問題請依 [SECURITY.md](SECURITY.md) 私下回報。

## 結構

```
Cargo.toml        workspace
crates/
  line-core/      Thrift compact 與 binary、pacing、錯誤型別
  line-android/   Android 平板用戶端
  line-sdk/       給程式呼叫的高階 API
  line-mcp/       MCP server，只呼叫 line-sdk
fixtures/         Python 版產生的對照資料，產生腳本在 python 分支 tests/fixtures_gen/
```

## 建置與測試

```sh
cargo build --release -p line-mcp
cargo test
```

CI 在 Linux 跑 fmt、clippy 與測試；macOS 與 Windows 只在平台相關程式碼變動或手動觸發時才跑。
`.mcpb` 套件由 Release workflow 手動觸發產生，素材在 `packaging/`。

## 授權

[MIT](LICENSE)。內含的第三方元件授權見 [packaging/THIRD_PARTY_NOTICES.txt](packaging/THIRD_PARTY_NOTICES.txt)。

「LINE」是 LY Corporation 的商標，本專案與 LY Corporation 無關。
