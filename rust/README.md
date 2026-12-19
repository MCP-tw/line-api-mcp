# line-api-mcp (Rust)

本目錄為 `line-api-mcp` 的 Rust 翻寫版本，原本的 Python 程式碼完整保留在專案根目錄。

## Workspace 結構

```
rust/
  Cargo.toml
  fixtures/
    android_config.json
    thrift_compact.json
    android_compact.json
    android_push_codec.json
    structs.json
  crates/
    line-thrift/
    line-core/
    line-android/
      src/
        config.rs       AndroidTabletDevice 與 locale/header 規則
        compact.rs      /CA5 與 /ECA5 緊湊訊息封包格式與回覆解析
        push_codec.rs   /PUSH/1/subs frame、SessionState、sync_request 與 xk8.d 0x92 解碼器
        structs.rs      Thrift struct 欄位對應與轉換器
        e2ee.rs         純 Rust X25519、AES-256-CBC/ECB/GCM、V1/V2 加解密與 negative cache
        settings.rs     AccountSettings、function.e2ee 政策與 CounterStore
        local_store.rs  帳號本地 profile/contacts/groups/read_ranges 儲存
        local_db.rs     InMemoryLocalDb 實作 MessageStore 與 unsend/edit/hide/remove
        push.rs         OperationProcessor 處理核心操作碼
        transport.rs    AndroidTransport 支援 x-lc、retry-after、refresh-required
        client.rs       AndroidClient 封裝 Thrift RPC 呼叫
        token_store.rs  android_tokens.json 讀寫與刪除
        qr_login.rs     QR 登入 RPC 建構與嚴格 keychain 解密驗證
        fullsync.rs     full sync 分類狀態機與重試縮減策略
        media_crypto.rs V2 媒體加解密、chunk hash 與 OBS 路徑建構
        mimemap.rs      副檔名對 MIME 查詢表
        backend.rs      AndroidBackend 實作 line_core::Backend
```

## 測試指令

產生 Python golden fixtures：

```powershell
python scripts/export_golden_fixtures.py
```

執行 Rust 全部測試：

```powershell
cargo test --offline --manifest-path rust/Cargo.toml
```
