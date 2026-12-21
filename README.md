# line-api-mcp

以 LINE for Android（平板副裝置）身分運作的 LINE 用戶端與 MCP server，Rust 實作。

Python 版保留在 `python` 分支。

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
