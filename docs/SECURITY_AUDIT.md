# Security audit: ScreenLink 1.1.0

| | |
|---|---|
| Date | December 2026 |
| Scope | All Python code (`screenlink/`), the web client (`screenlink/client/web/`), configuration, dependencies, documentation |
| Method | Manual review of every trust boundary in [THREAT_MODEL.md](THREAT_MODEL.md), `ruff` security rules (`S`), `mypy`, `pip-audit`, a secret scan, and automated tests for each finding |
| Result | 4 high, 4 medium and 3 low findings. All high and medium findings are **fixed and covered by tests**; 2 low findings are accepted and documented |

## Findings

### H1 (High, fixed): view-only sessions could use file transfer, clipboard, recordings and settings

The view-only check covered only mouse/keyboard (`input.*`) and window commands. A session the host allowed as **view only** could still:
- upload and download files;
- read and set the clipboard;
- start recordings, save macros and change stream settings.

**Fix:** a server-side allowlist `VIEWER_COMMANDS` (`auth`, `ping`, `ack`, `metrics`, `monitors.list`, `stream.keyframe`, `safety.status`, `safety.panic`), checked for every message before dispatch (`Host.execute`). **Test:** `test_viewer_can_only_watch`.

### H2 (High, fixed): REST endpoints ignored the approved role

A token the host approved as view-only could call `/api/snapshot` and `/api/files/download`. **Fix:** `Server.require_auth(control=True)` checks that the token has a live connection with the controller role. Only `/api/metrics` and `/api/panic` accept viewers. **Test:** `test_rest_needs_live_controller_connection_for_pairing_tokens`.

### H3 (High, fixed): REST approval outlived the connection

Once approved, a pairing token kept REST access for its 12-hour lifetime, even after the person disconnected. **Fix:** REST access is tied to the number of live, approved connections for the token. It ends when the last one closes. **Test:** same as H2.

### H4 (High, fixed): pairing tokens survived the emergency stop

After **Stop** / panic and a resume, old pairing tokens still authenticated; only the Allow popup stood in the way. **Fix:** `Host.panic_hooks` lets the server revoke every pairing-issued token and approval on panic. **Test:** `test_panic_revokes_pairing_tokens`.

### M1 (Medium, fixed): no way to log out

**Disconnect** closed the socket but left the token valid. **Fix:** `POST /api/logout` revokes the token, and the web client calls it on Disconnect. **Test:** `test_logout_revokes_token`.

### M2 (Medium, fixed): recordings could fill the disk and were not visible to the host

The old recorder wrote MJPEG with no disk checks, no retention and no on-screen sign. **Fix:**
- refuses to start below `min_free_mb`, and stops at half of it;
- `max_total_mb` cap and `retention_days` cleanup, run hourly;
- always-on-top **Recording your screen** sign with a timer and a Stop button on the host;
- terminal log lines when a recording starts, stops or is deleted.

**Tests:** `test_record_refuses_when_disk_too_full_and_when_disabled`, `test_store_cleanup_by_age_and_total_size`.

### M3 (Medium, fixed): path traversal surface in the new recording API

**Design:** recording ids must match `^\d{8}-\d{6}-[0-9a-f]{6}$`, and downloadable files come from a fixed name map (`video`, `index`, `export.mp4`, `export.webm`). User input never becomes a path. **Test:** `test_store_rejects_bad_ids_and_traversal`; the API test probes `..` and unknown file names.

### M4 (Medium, fixed): `Content-Disposition` header injection via recording names

Recording names are user-supplied and appear in the download file name. **Fix:** names are reduced to `[A-Za-z0-9_.-]` before they go into the header.

### L1 (Low, accepted): plain HTTP on LAN

Traffic is not encrypted unless TLS is configured. **Mitigation:**
- `share` prints a warning;
- TLS is supported (`--tls-cert/--tls-key`);
- SECURITY.md and TROUBLESHOOTING.md recommend TLS, a VPN or an SSH tunnel.

### L2 (Low, accepted): `connect-src ws: wss:` in the CSP

This allows WebSocket connections to any host from the page. Script injection is already blocked (`script-src 'self'`, no `innerHTML` with dynamic data), and restricting it to `'self'` breaks Safari before 15.4. Revisit when older Safari support is dropped.

### L3 (Low, fixed): weak hash warning

`sha1` is used only to notice clipboard changes, never for security. Marked `usedforsecurity=False`.

## Checks with no findings

- **Secrets:** no tokens, keys or passwords in the code, tests or docs. `.env`, `*.pem`, `*.key` and local configs are git-ignored. Tokens are generated at runtime with `secrets`.
- **Dependencies:** `pip-audit -r requirements.txt` reports no known vulnerabilities (mss 10.2, Pillow 13.0, numpy 2.5, aiohttp 3.14, pynput 1.8, PyYAML 6.0).
- **Injection:** no `shell=True`, `eval`, `exec` or `pickle`. Subprocess calls use fixed argument lists. YAML uses `safe_load`.
- **Input validation:** every WebSocket message is validated against `commands.SCHEMA`, which checks types, ranges, enums and lengths. Unknown fields and commands are rejected.
- **Authentication:** tokens are compared in constant time (`hmac.compare_digest`); per-IP rate limiting; auth must be the first WebSocket message, within a timeout.
- **Clickjacking and CSWSH:** `X-Frame-Options: DENY`, `frame-ancestors 'none'`, WebSocket Origin check.
- **File transfer:** sandboxed to one root (`safe_join` resolves and checks the prefix), names sanitized, SHA-256 integrity check, size limits, partial uploads cleaned up.
- **SSRF:** the server never fetches URLs. **CSRF:** every state-changing REST call needs a bearer token in a header, which cross-site forms can't send.

## How to re-run

```bash
pip install -r requirements-dev.txt
ruff check screenlink tests          # includes the S (bandit) security rules
mypy
pip-audit -r requirements.txt
pytest -q                            # includes the authorization tests listed above
```

CI runs all of these on every push, plus CodeQL and a gitleaks secret scan (`.github/workflows/`).
