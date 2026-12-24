# line-mcp

English | [繁體中文](README.zh-TW.md)

A LINE client and MCP server, written in Rust, that runs as a LINE for Android tablet (secondary device). It lets Claude and other MCP clients read and send on your LINE: chats, stickers, media, notes, announcements, posts, albums, locations, and voice calls.

> **Unofficial project. Read [DISCLAIMER.md](DISCLAIMER.md) before use.** Using an unofficial client may violate LINE's Terms of Use and get your account suspended, and everything is sent for real from your account. Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Install

### Claude Desktop

Download the `.mcpb` for your platform from [Releases](https://github.com/MCP-tw/line-mcp/releases) and open it with Claude Desktop.

| Platform | File |
|---|---|
| macOS Apple Silicon | `line-mcp-<version>-macos-arm64.mcpb` |
| macOS Intel | `line-mcp-<version>-macos-x86_64.mcpb` |
| Windows x64 | `line-mcp-<version>-windows-x64.mcpb` |
| Linux x64 | `line-mcp-<version>-linux-x64.mcpb` (sends H.264 videos only) |

### Claude Code

```sh
cargo build --release -p line-mcp
claude mcp add line -- /path/to/target/release/line-mcp
```

### Log in

Ask Claude to call `line_login`, then scan the QR code with LINE on your phone and enter the PIN there if one appears. Logging in takes over the account's tablet slot.

## Layout

```
Cargo.toml        workspace
crates/
  line-core/      Thrift compact and binary, pacing, error types
  line-store/     SQLCipher-encrypted local database
  line-android/   Android tablet client
  line-sdk/       high-level API for programs
  line-mcp/       MCP server, calls only line-sdk
fixtures/         reference data produced by the Python version; generators on the python branch in tests/fixtures_gen/
packaging/        .mcpb bundle assets
```

The Python version is kept on the `python` branch.

## Build and test

```sh
cargo build --release -p line-mcp
cargo test
```

Push notifications need LINE's Firebase API key at build time: set `LINE_FIREBASE_API_KEY` to the `google_api_key` string in the LINE APK, as an environment variable or under `[env]` in the git-ignored `.cargo/config.toml`. Without it everything else works and nothing connects to Google.

The connection to LINE is shared by every running copy: one at a time holds it. Like the app, it goes to the background after a random 3 to 10 minutes without use, disconnects 30 seconds later, and reconnects on the next tool call. Subscriptions keep it open. While disconnected it waits for push notifications through Google (FCM), as the app does: a push reconnects it in the background for 30 seconds to sync. LINE decides what it pushes. Set `LINE_ANDROID_FCM=0` to turn this off.

No ffmpeg or other external programs are needed: video goes through AVFoundation on macOS, Media Foundation on Windows, and the bundled OpenH264 and FDK AAC on Linux.

CI runs fmt, clippy and the tests on Linux; macOS and Windows run only when platform-specific code changes or on manual dispatch. The `.mcpb` bundles are built by the manually triggered Release workflow.

## License

[MIT](LICENSE). Licenses of bundled third-party components are in [packaging/THIRD_PARTY_NOTICES.txt](packaging/THIRD_PARTY_NOTICES.txt).

"LINE" is a trademark of LY Corporation. This project is not affiliated with LY Corporation.
