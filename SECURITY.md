# Security Policy

English | [繁體中文](SECURITY.zh-TW.md)

## Reporting a vulnerability

If you find an issue that could leak tokens, end-to-end encryption keys, or message contents, or let someone else operate an account, **do not open a public issue**.

Report it privately through GitHub [Private vulnerability reporting](https://github.com/MCP-tw/line-api-mcp/security/advisories/new) and include:

- Affected version and platform (macOS arm64 / x86_64, Windows x64)
- Steps to reproduce
- Possible impact

Do not include real tokens, keys, account IDs, or chat contents in the report.

## Supported versions

Only the latest release receives security fixes.

## Local data

| Data | Location | Protection |
|---|---|---|
| Login tokens, E2EE private keys, contacts, groups, messages, sticker descriptions | `~/.line-client/line.db` | SQLCipher encryption with a key derived by HKDF-SHA256 from the machine's hardware identifier; file mode 0600, folder 0700 |
| Downloaded media | `~/Downloads/LINE/`, configurable with `LINE_DOWNLOAD_DIR` | Plain files, not encrypted |

Hardware identifier: IOPlatformUUID on macOS, MachineGuid on Windows. The encryption only prevents the database file from being read after it is copied to another computer; it does not protect against programs running on the same computer.

## Revoking access

1. In LINE on your phone, go to Settings → Account → Devices and sign out the tablet device.
2. Delete `~/.line-client`.

See [DISCLAIMER.md](DISCLAIMER.md) for the full risk notes.
