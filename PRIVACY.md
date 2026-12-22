# Privacy Policy

Last updated: 22 December 2026 · Applies to ScreenLink 1.0.0 and later. See also the [Terms and Conditions](TERMS.md).

ScreenLink is self-hosted software. There is no ScreenLink company server, account or cloud: everything runs on the computer you start it on.

## What ScreenLink does not do

- It doesn't send telemetry, analytics, crash reports or usage data anywhere.
- It doesn't contact any server on the internet. The only network traffic is between your computer and the browsers you let in.
- It doesn't create accounts or store names, emails or passwords.
- It doesn't record anything unless someone with control starts a recording. You then see a red **Recording your screen** sign on your screen for as long as it runs, with a **Stop recording** button.

## What is processed, and where it lives

| Data | Where | How long |
|------|-------|----------|
| Your screen image | Streamed live to the connected browsers; not stored | Only while someone is connected |
| Mouse and keyboard input from a controller | Applied on your computer; not stored | n/a |
| Recordings (screen video only, **no audio**) | `~/.screenlink/recordings/` on your computer | Deleted automatically after `recording.retention_days` (default 30) or when the folder passes `recording.max_total_mb` (default 10 GB); or delete them any time |
| Screenshots | `~/.screenlink/snapshots/` | Until you delete them |
| Files sent with file transfer | `~/ScreenLinkTransfers/` (the only folder file transfer can reach) | Until you delete them |
| Macros and window layouts | `~/.screenlink/macros.json`, `layouts.json` | Until you delete them |
| Clipboard text | Sent between the two computers only when you press a clipboard button or turn on sync | Not stored |
| Connection log | The terminal window (IP address, connect and disconnect times, recording start and stop) | Not written to disk unless you redirect it |

## What ScreenLink changes on your computer

- **Windows Firewall, only with your consent.** On a *Public* network, `share` asks once through the Windows Yes/No (UAC) prompt to add an inbound rule named `ScreenLink-TCP-<port>` for its port. Without your click nothing changes. Remove it any time in Windows Defender Firewall → Inbound Rules, or with `netsh advfirewall firewall delete rule name=ScreenLink-TCP-8765`.
- **Your clipboard, only when you click.** **Copy IP**, **Copy address** and **Copy link** in the ScreenLink window put that text on your clipboard.

## Your controls

- **Allow / Deny:** nobody connects without your click. Choose **Allow view only** to share without giving control.
- **Lock remote input (view only)** from the toolbar, or start with `--view-only`.
- **Stop sharing** (or `Ctrl+Alt+Shift+Q`): disconnects everyone, stops recording and invalidates all session tokens. Nobody can connect until you click **Resume sharing**, which issues a new pairing code.
- **Recordings → Delete** removes a recording and all its files (video, index, telemetry and exports) right away. `recording.enabled: false` turns recording off completely.
- **Delete everything:** stop ScreenLink and delete `~/.screenlink/` and `~/ScreenLinkTransfers/`. Nothing else is stored.

## The browser side

The web page stores one item, the session token, in `sessionStorage`. It disappears when the tab closes; **Disconnect** also revokes it on the host. "Record what I see to this device" saves a video file straight to your downloads folder and never uploads it.

## Recording other people

If your screen shows other people (video calls, chats, email), they may have a right to know they're being recorded. Laws differ by country. Get consent before you record.

## Changes to this policy

If a future release changes what ScreenLink processes, this file is updated in the same release and the change is listed in [CHANGELOG.md](CHANGELOG.md).

## Contact

Questions or requests about privacy:

**Chekuri Satyanarayana Raja Varma**, creator and developer of ScreenLink

- Email: [satyanarayanarajavarma@gmail.com](mailto:satyanarayanarajavarma@gmail.com)
- Phone: +91 79934 16574
- GitHub: [github.com/chsrajavarma8/screenlink](https://github.com/chsrajavarma8/screenlink)
