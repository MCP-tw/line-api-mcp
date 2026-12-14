"""LINE clients. Entry point: `from src.account import open_account`.

  account/  the SDK: Account (platform-independent rules) + Backend / Platform interfaces
  chrome/   Chrome-extension platform (JSON gateway, HMAC + LTSM WASM via Node signer)
  native/   LINE for Mac platform (Thrift Compact over HTTP/2 to legy)
  mcp/      MCP server: Account methods as tools (LINE_PLATFORM picks the platform)
  common/   shared: Thrift codec, login page, media prep, pacing, token store, QR text
"""
