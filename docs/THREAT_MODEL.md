# Threat model

Method: STRIDE over the data flows below. It was last reviewed for v1.0.0 (December 2026).

## System and trust boundaries

```
 ┌──────────────── host computer (trusted) ────────────────┐
 │  person at the keyboard ── Allow/Deny popup, Stop,      │
 │                            recording sign, panic key    │
 │  ScreenLink process ── capture ── encode ──┐            │
 │        │  input injection, windows, files  │            │
 │        └── ~/.screenlink (recordings, ...) │            │
 └────────────────────────────────────────────┼────────────┘
                     TB1: network (LAN / tunnel / TLS)
 ┌────────────────────────────────────────────┼────────────┐
 │ remote browser (semi-trusted after Allow)  ▼            │
 │   web client (same-origin static files)  ◄─ WebSocket   │
 └─────────────────────────────────────────────────────────┘
 TB2: other web pages open in the remote or host browser (untrusted)
```

Assets, from most to least sensitive:

1. Control of the host: input injection and window control.
2. The live screen and recordings.
3. Files in the transfer folder, and the clipboard.
4. Availability of the host machine.

## Adversaries

| ID | Adversary | Capability |
|----|-----------|------------|
| A1 | LAN attacker | Can reach the port and sniff plain HTTP; knows neither the token nor the code |
| A2 | Malicious website | Runs JavaScript in a browser on the host or the viewer machine |
| A3 | Approved viewer | Allowed in with **view only** and tries to get more |
| A4 | Approved controller | Legitimately controls the host; may try to persist or hide |
| A5 | Code-guessing attacker | Tries pairing codes or tokens |

## Threats and mitigations

| # | STRIDE | Threat | Mitigation | Status |
|---|--------|--------|-----------|--------|
| T1 | S | A1/A5 guesses the pairing code | 6 digits, single use, expires after 5 min, rotates after 20 failures, rate limit of 5 attempts / 60 s per IP | Mitigated |
| T2 | S | A1 steals a token from the URL | The token goes in the `#fragment` (never sent to the server or logged) and is stripped from the address bar on load | Mitigated |
| T3 | S/E | A valid code is leaked, e.g. shoulder-surfed | **Host approval popup** for every non-local connection; default Deny; 30 s timeout | Mitigated |
| T4 | T/I | A1 sniffs or alters plain HTTP on the LAN | Optional TLS (`--tls-cert/--tls-key`); the docs recommend TLS, a VPN or an SSH tunnel off trusted networks | **Accepted risk** on plain-HTTP LAN use |
| T5 | S/E | A2 opens a WebSocket from another site (CSWSH) | Origin check against the host's own origins and an allowlist; auth is the first message | Mitigated |
| T6 | T | A2 clickjacks the UI | `X-Frame-Options: DENY`, CSP `frame-ancestors 'none'` | Mitigated |
| T7 | T | XSS in the client via window titles, file names or recording names | Every dynamic text goes through `textContent`; CSP has no `unsafe-inline` scripts | Mitigated |
| T8 | E | A3 uses file transfer, clipboard, recordings or settings | `VIEWER_COMMANDS` allowlist checked server-side for every message | **Fixed before 1.0.0** |
| T9 | E | A3 uses a view-only token for REST snapshots or file downloads | REST needs a live approved connection; sensitive endpoints need the controller role | **Fixed before 1.0.0** |
| T10 | E | A token stays usable after disconnect, logout or panic | Logout revokes; panic revokes all pairing tokens; REST access ends with the connection | **Fixed before 1.0.0** |
| T11 | T/I | Path traversal in file transfer, snapshots or recordings | `safe_join` sandbox for transfers; strict regex ids for snapshots and recordings; fixed file-name map | Mitigated |
| T12 | D | Huge uploads or messages | Message cap of 6 MB, file cap of 200 MB, chunk size limit, `client_max_size`, `max_clients` (also counts connections that haven't authenticated yet), at most 16 open uploads (4 per session), bounded rate-limiter memory | Mitigated |
| T13 | D | A recording fills the disk | Refuses to start below `min_free_mb`; stops at half of it; total-size cap and retention cleanup | **Fixed before 1.0.0** |
| T14 | R/I | A4 records the host secretly | Always-on-top host sign with a timer and Stop button; terminal log line; recording needs a controller | **Fixed before 1.0.0** |
| T15 | E | A4 leaves input stuck (held keys) | `release_all` on disconnect, window blur, panic and view-only | Mitigated |
| T16 | E | A remote user reaches elevated windows or the secure desktop | Not possible by OS design (UIPI, secure desktop); documented | n/a |
| T17 | I | The approval popup can be dismissed by injected input | The popup only exists *before* the requester has any input rights; Enter and Esc both deny | Mitigated |
| T18 | S | Unauthenticated LAN binding by mistake | `validate()` refuses `auth: false` on non-loopback addresses without `--allow-insecure-lan` | Mitigated |
| T19 | S/I | The one-click link (`#code=…`) is forwarded, screenshotted or seen by someone else | The code is single use and expires after 5 minutes; it sits in the URL fragment, so it never reaches server logs or proxies, and the page removes it from the address bar right away; the host still clicks **Allow** | Mitigated |
| T20 | S | Opening the firewall on a *Public* network exposes the page to everyone on that Wi-Fi | Only after the Windows UAC consent prompt (or an explicit `--add-firewall-rule`), only for the ScreenLink TCP port; pairing code and **Allow** still required; `--no-firewall-rule` opts out | Accepted (by consent) |
| T21 | D/E | A code is used up, or someone gets in, while an emergency stop is active | Pairing returns 503 without consuming the code; WebSockets are refused; resuming needs the host (popup button, Enter in the host terminal, or loopback `POST /api/resume` with the token) and issues a fresh code | Mitigated |

## Residual risks and recommendations

- **Plain HTTP on a LAN** (T4). Anyone who can sniff the Wi-Fi can see the stream and keystrokes. Use TLS or a VPN on networks you don't fully trust.
- **An approved controller is fully trusted.** Like any remote-desktop tool, they can do anything you can. Use **Allow view only** unless control is needed.
- **No internet relay or NAT traversal is built in.** Exposing the port to the internet with port forwarding is **not** recommended; use a VPN or an authenticated tunnel.
