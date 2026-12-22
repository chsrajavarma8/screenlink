# Security policy

ScreenLink gives another person your screen, mouse and keyboard. Security bugs therefore matter more here than in most projects, and reports are very welcome.

## Supported versions

| Version | Supported |
|---------|-----------|
| 1.0.x   | Yes       |
| Unreleased development builds | No. Use the latest [release](https://github.com/chsrajavarma8/screenlink/releases). |

## Reporting a vulnerability

**Please don't open a public issue for security problems.**

Use GitHub's private reporting: **Security → Report a vulnerability** on
<https://github.com/chsrajavarma8/screenlink/security/advisories/new>,
or email the developer, Chekuri Satyanarayana Raja Varma, at
[satyanarayanarajavarma@gmail.com](mailto:satyanarayanarajavarma@gmail.com) with "ScreenLink security" in the subject.

Please include:

- what an attacker can do, and from where (same computer, same LAN, the internet);
- steps to reproduce, with the ScreenLink version, OS and browser;
- whether the attack needs the pairing code, the token, or the host clicking **Allow**.

What to expect:

- an acknowledgement within 7 days;
- a fix or mitigation plan within 30 days for confirmed issues (sooner for critical ones);
- credit in the release notes, unless you prefer to stay anonymous.

Please give us a reasonable time to release a fix before you publish details.

## Scope

In scope: authentication, pairing, the Allow/Deny approval, authorization (controller vs viewer), the WebSocket protocol, the REST API, file transfer (path traversal, size limits), recordings, the web client (XSS, CSRF, clickjacking), and anything that lets input reach the host without the host's consent.

Out of scope:

- attacks that need an attacker who already controls the host computer or its user account;
- plain-HTTP traffic being readable on a network you don't trust. This is documented; use `--tls-cert/--tls-key`, a VPN or an SSH tunnel;
- denial of service from a client the host has already allowed in (they can also just press keys).

## Security model in brief

The full model is in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), and the latest review is in [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md).

- **Local by default.** ScreenLink listens on `127.0.0.1`. Binding to the LAN without authentication is refused.
- **Two keys to get in.** First a secret: a random token, or a single-use 6-digit pairing code that expires after 5 minutes, with per-IP rate limiting. Then the **host's explicit Allow** in a popup, for every new connection. No answer means deny.
- **Least privilege.** A view-only session can only watch. REST endpoints need a live, host-approved connection, and screenshots, files and recordings also need control rights.
- **Kill switch.** `Ctrl+Alt+Shift+Q` (or **Stop**) releases all held keys, disconnects everyone, stops recording and revokes every pairing token.
- **Visible recording.** The host sees a red "Recording your screen" sign whenever a recording runs.
- **Browser hardening.** Strict CSP (no inline scripts), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, and an Origin check on the WebSocket against cross-site hijacking.
- **No secrets in code.** Tokens are generated at runtime. Configuration comes from files or `.env`, which git ignores.
