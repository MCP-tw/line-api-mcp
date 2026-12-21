# line-api-mcp

以 LINE for Android（平板副裝置）身分運作的 LINE 用戶端與 MCP server，Rust 實作。

Python 版保留在 `python` 分支。

## 結構

```
Cargo.toml        workspace
crates/
  line-thrift/    Thrift compact protocol
  line-core/      共用型別、錯誤與 Backend trait
  line-android/   Android 平板用戶端：登入、RPC、E2EE、推播、本機資料庫、媒體
  line-mcp/       MCP server（stdio，http feature 提供 HTTP / SSE）
fixtures/         由 Python 版產生的對照資料，測試用
```

## 建置與測試

```sh
cargo build --release -p line-mcp
cargo test
```
