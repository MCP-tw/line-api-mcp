# Disclaimer and Risks

English | [繁體中文](DISCLAIMER.zh-TW.md)

Read this in full before use. By downloading, building, installing, or running this project, you acknowledge the risks below and accept them as your own.

## Unofficial project

- This is an **unofficial** third-party client. It is not affiliated with, authorized, endorsed, or supported by LINE Corporation, LY Corporation, or their affiliates.
- "LINE" and its logo are trademarks of LY Corporation and are mentioned here for descriptive purposes only.
- This project talks to LINE's servers as a LINE for Android tablet (secondary device). The protocol comes from public information and reverse engineering and may stop working at any time if LINE changes it.

## Account risks

- Using an unofficial client **may violate LINE's Terms of Use**. LINE may restrict, suspend, or delete accounts that violate them, including permanently.
- Logging in takes over the account's **tablet slot**; LINE on an existing tablet will be signed out.
- Frequent or unusual activity (mass messaging, mass friend adds, many lookups in a short time, runaway auto-replies, and so on) raises the chance of detection and restriction.
- The authors cannot guarantee you won't be detected and cannot help lift any account restriction. **Do not use it on an account you cannot afford to lose.**

## Effects on other people

- Messages, stickers, media, calls, posts, reactions, and unsends sent through this project are sent for real from **your account**; recipients cannot tell the difference.
- When an AI assistant such as Claude operates it, confirm the recipient and the content before every send. The AI may misread instructions, pick the wrong person, or produce inappropriate content. **You are responsible for all results.**
- Incoming messages are written by other people and may contain text that tries to make the AI act. Do not let the AI run commands, open links, or send data because a chat says so.
- Follow local law and respect other people's privacy. Do not use this project for harassment, fraud, spam, recording or monitoring without consent, collecting other people's personal data, or any unlawful purpose. Get the other person's consent before recording a voice call.

## Data and security

- Login tokens, end-to-end encryption private keys, contacts, groups, and messages are stored locally in `~/.line-client/line.db`.
- The database is encrypted with SQLCipher using a key derived from this machine's hardware identifier. This only prevents the file from being read after it is copied to another computer; **people or programs that can use this computer may still get at the contents**.
- If your computer is lost or you suspect a leak, immediately sign out the tablet device in LINE on your phone (Settings → Account → Devices) and delete `~/.line-client`.
- By default the MCP server only talks to the local client over stdio. If you expose it over HTTP/SSE, always set a token and restrict origins, or anyone who can reach the port can operate your account.
- See [SECURITY.md](SECURITY.md) for how to report security issues.

## No warranty

This project is provided "as is" under the [MIT License](LICENSE), without warranty of any kind, express or implied. The authors and contributors are not liable for any loss arising from its use, including but not limited to account suspension, data loss, misdelivered messages, privacy breaches, or legal liability.
