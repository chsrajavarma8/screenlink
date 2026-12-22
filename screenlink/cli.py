"""Command line interface.

    python -m screenlink serve   [options]      run the host (default command)
    python -m screenlink monitors               list monitors
    python -m screenlink windows                list windows
    python -m screenlink bench-local            capture+encode benchmark, 30 vs 60 FPS (no network)
    python -m screenlink bench  --url ... --token ...   end-to-end benchmark against a running host
    python -m screenlink client --url ... --token ...   minimal Python test client
    python -m screenlink about                  version, license, terms, privacy and developer contact

ScreenLink.exe (the Windows build) takes the same commands; double-clicked with no
arguments it runs ``share``, so the window shows the address and pairing code to send.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import socket
import subprocess
import sys
import time
from typing import Any

from . import __version__
from .config import PRESETS, is_loopback, load_config

REPO_URL = "https://github.com/chsrajavarma8/screenlink"
DEVELOPER = "Chekuri Satyanarayana Raja Varma"
DEVELOPER_EMAIL = "satyanarayanarajavarma@gmail.com"
DEVELOPER_PHONE = "+91 79934 16574"
ABOUT_TEXT = f"""ScreenLink {__version__}: self-hosted remote desktop in your browser.
Free and open source under the MIT License.

Terms and Conditions: {REPO_URL}/blob/main/TERMS.md
Privacy Policy:       {REPO_URL}/blob/main/PRIVACY.md
Source and releases:  {REPO_URL}

Only use ScreenLink on computers you own or have permission to access.

Created by {DEVELOPER}
  Email: {DEVELOPER_EMAIL}
  Phone: {DEVELOPER_PHONE}"""


def is_frozen() -> bool:
    """True when running as the PyInstaller-built ScreenLink.exe."""
    return bool(getattr(sys, "frozen", False))


def _lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the outbound interface
            return s.getsockname()[0]
    except OSError:
        return None


def _is_private_lan(ip: str) -> bool:
    """192.168/16, 10/8, 172.16/12 -- excludes loopback, link-local and 100.64/10 (CGNAT/VPN)."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and a.is_private and not (a.is_loopback or a.is_link_local
                                                    or a in ipaddress.ip_network("100.64.0.0/10"))


def _lan_ips() -> list[str]:
    """Private IPv4 addresses of this machine, the one used for outbound traffic first."""
    found: list[str] = []
    primary = _lan_ip()
    if primary and _is_private_lan(primary):
        found.append(primary)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if _is_private_lan(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass
    return found


def _network_label() -> str | None:
    """Human description of the active network, e.g. 'HomeWiFi (Private)' on Windows."""
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-NetConnectionProfile | Select-Object -First 1 | "
                              "ForEach-Object { $_.Name + '|' + $_.NetworkCategory }"],
                             capture_output=True, text=True, timeout=8).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if "|" not in out:
        return None
    name, cat = out.split("|", 1)
    return f"{name} ({cat})"


def _windows_network_category() -> str | None:
    """'Private' / 'Public' / 'DomainAuthenticated' for the active network (Windows only)."""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-NetConnectionProfile | Select-Object -First 1).NetworkCategory"],
                             capture_output=True, text=True, timeout=8).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


FIREWALL_PROFILES = "private,public"


def _firewall_rule_name(port: int) -> str:
    return f"ScreenLink-TCP-{port}"


def _netsh(*args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["netsh", "advfirewall", *args], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return None


def _firewall_rule_ok(port: int) -> bool:
    """True if our inbound rule for ``port`` exists and covers Public networks too."""
    r = _netsh("firewall", "show", "rule", f"name={_firewall_rule_name(port)}")
    if r is None or r.returncode != 0:
        return False
    lines = r.stdout.splitlines()
    profiles = next((ln.split(":", 1)[1] for ln in lines if ln.strip().lower().startswith("profiles")), "")
    # netsh prints "Profiles: Private,Public" (or "Domain,Private,Public"); other UI languages may label it
    # differently, so an existing rule we can't parse counts as fine
    return not profiles or "public" in profiles.lower()


def _public_inbound_blocked() -> bool:
    """Windows 'Block all incoming connections, including allowed apps' is on for Public networks."""
    r = _netsh("show", "publicprofile")
    return r is not None and "blockinboundalways" in r.stdout.replace(" ", "").lower()


def _is_windows_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return False


def _add_windows_firewall_rule(port: int) -> str:
    """Allow inbound TCP ``port`` on Private and Public networks.

    Runs netsh directly from an Administrator terminal; otherwise asks for permission
    with the normal Windows UAC prompt (one time: the rule stays until removed).
    """
    name = _firewall_rule_name(port)
    if _firewall_rule_ok(port):
        return f"allowed (rule '{name}', Private and Public networks)"
    delete = ["firewall", "delete", "rule", f"name={name}"]
    add = ["firewall", "add", "rule", f"name={name}", "dir=in", "action=allow", "protocol=TCP",
           f"localport={port}", f"profile={FIREWALL_PROFILES}"]
    if _is_windows_admin():
        _netsh(*delete)
        r = _netsh(*add)
        ok = r is not None and r.returncode == 0
    else:
        print(f"[screenlink] Asking Windows for permission to open TCP {port} in the firewall "
              "(click 'Yes' on the prompt)...", flush=True)
        script = ("netsh advfirewall " + " ".join(delete) + " >nul 2>&1 & netsh advfirewall " + " ".join(add))
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Start-Process cmd -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "
                            f"'/c {script}'"], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass
        ok = _firewall_rule_ok(port)
    if ok:
        return f"opened TCP {port} for Private and Public networks (rule '{name}')"
    return ("could not add the firewall rule (permission declined?). Click 'Allow' and tick BOTH Private and "
            "Public when Windows asks, or run once as Administrator with --add-firewall-rule")


def quick_link(base: str, code: str | None) -> str:
    """One-click link: the pairing code rides in the #fragment (never sent to the server or logged)."""
    return f"{base}#code={code}" if code else base


def _print_share_box(scheme: str, port: int, auth, cfg, host, add_firewall_rule: bool,
                     auto_firewall: bool = True) -> str | None:
    """Print what to send; returns the LAN base URL (or None when no LAN address was found)."""
    from .platform_utils import IS_WINDOWS
    ips = _lan_ips()
    base = f"{scheme}://{ips[0]}:{port}/" if ips else None
    bar = "#" * 72
    out = [bar, "  SHARE WITH A FRIEND ON THE SAME WI-FI", bar]
    if base is None:
        out.append("  ! No Wi-Fi/LAN address found. Are you connected to a network?")
    else:
        if auth.pairing_code:
            out.append("  FASTEST -- send this ONE link, it connects in one click (code included):")
            out.append(f"    {quick_link(base, auth.pairing_code)}")
            out.append("  (a share window with this link, a QR code and 'Copy link' is open on your screen)")
            out.append("")
            out.append("  Or send these two things:")
        else:
            out.append("  Send your friend these two things:")
        out.append(f"    1. Open in Chrome or Edge:  {scheme}://{ips[0]}:{port}/")
        for other in ips[1:]:
            out.append(f"       (if that doesn't load, try {scheme}://{other}:{port}/)")
        if auth.pairing_code:
            out.append(f"    2. Pairing code:            {auth.pairing_code}   "
                       f"(single use, valid {cfg.server.pairing_ttl_s // 60} min; a new one prints automatically)")
        elif auth.enabled:
            out.append(f"    2. Access token:            {auth.token}")
        out.append("  They don't need to install anything.")
        if cfg.control.require_approval:
            out.append("  When they connect, a popup on THIS laptop asks you to Allow or Deny.")
    out.append("")
    if IS_WINDOWS:
        cat = _windows_network_category()
        public = cat == "Public"
        if add_firewall_rule or (public and auto_firewall and not _firewall_rule_ok(port)):
            out.append("  Firewall: " + _add_windows_firewall_rule(port))
        elif _firewall_rule_ok(port):
            out.append(f"  Firewall: allowed (rule '{_firewall_rule_name(port)}', Private and Public networks)")
        else:
            out.append("  Firewall: if Windows asks, click 'Allow' and tick Private AND Public networks.")
            out.append("            (or run once with --add-firewall-rule)")
        if public:
            out.append("  This Wi-Fi is set to 'Public': sharing works, but anyone on this network can open")
            out.append("  the page. They still need the pairing code AND your click on Allow.")
            out.append("  Some public/guest Wi-Fi blocks devices from reaching each other; if your friend")
            out.append("  can't connect, use a phone hotspot or your home Wi-Fi.")
            if _public_inbound_blocked():
                out.append("  ! Windows is set to block ALL incoming connections on Public networks. Turn off")
                out.append("    'Block all incoming connections' in Windows Security > Firewall > Public network.")
    out.append("  Only share on networks you trust -- traffic on plain http is not encrypted.")
    if cfg.control.panic_hotkey:
        out.append(f"  STOP everything instantly: {cfg.control.panic_hotkey.upper()}   |   end sharing: Ctrl+C")
    if not host.safety.control_allowed:
        out.append("  Your friend can WATCH only (view-only). Toggle control with the View-only button.")
    out.append(bar)
    print("\n".join(out), flush=True)
    return base


def _serve_overrides(a: argparse.Namespace) -> dict[str, Any]:
    o: dict[str, Any] = {"stream": {}, "server": {}, "control": {}, "files": {}}
    s, sv, c = o["stream"], o["server"], o["control"]
    if a.preset:
        s["preset"] = a.preset
    for k in ("fps", "monitor", "scale", "quality", "format", "width", "height"):
        v = getattr(a, k)
        if v is not None:
            s[k] = v
    if a.region:
        s["region"] = [int(v) for v in a.region.split(",")]
    if a.capture_backend:
        s["capture_backend"] = a.capture_backend
    if a.synthetic:
        s["capture_backend"] = "synthetic"
    if a.no_change_detect:
        s["change_detect"] = False
    if a.no_auto_quality:
        s["auto_quality"] = False
    if a.host:
        sv["host"] = a.host
    if a.port:
        sv["port"] = a.port
    if a.token:
        sv["token"] = a.token
    if a.no_auth:
        sv["auth"] = False
    if a.no_pairing:
        sv["pairing"] = False
    if a.allow_insecure_lan:
        sv["allow_insecure_lan"] = True
    if a.tls_cert:
        sv["tls_cert"], sv["tls_key"] = a.tls_cert, a.tls_key
    if a.view_only:
        c["view_only"] = True
    if a.no_input:
        c["input_enabled"] = False
    if a.panic_hotkey is not None:
        c["panic_hotkey"] = a.panic_hotkey
    if a.panic_action:
        c["panic_action"] = a.panic_action
    if a.clipboard_sync:
        c["clipboard_sync"] = True
    if a.no_approval:
        c["require_approval"] = False
    if a.banner:
        c["host_banner"] = True
    if a.no_files:
        o["files"]["enabled"] = False
    if a.files_root:
        o["files"]["root"] = a.files_root
    if a.log_level:
        o["log_level"] = a.log_level
    return {k: v for k, v in o.items() if v != {}}


def cmd_serve(a: argparse.Namespace) -> int:
    try:
        cfg = load_config(a.config, _serve_overrides(a))
    except ValueError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return 2
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    from aiohttp import web
    from .host import Host
    from .platform_utils import platform_warnings
    from .transport.auth import Authenticator
    from .transport.server import Server, ssl_context

    sv = cfg.server
    auth = Authenticator(sv.auth, sv.token, sv.pairing, sv.pairing_ttl_s)
    host = Host(cfg)
    server = Server(host, auth)
    scheme = "https" if sv.tls_cert else "http"
    bar = "=" * 72
    lines = [bar, f" ScreenLink {__version__}  |  {cfg.stream.fps:g} FPS  |  preset {cfg.stream.preset or 'custom'}"
                  f"  |  {cfg.stream.format} q{cfg.stream.quality} x{cfg.stream.scale}"]
    shown_host = "127.0.0.1" if sv.host in ("0.0.0.0", "::", "") else sv.host
    frag = f"#token={auth.token}" if sv.auth else ""
    lines.append(f" Local:   {scheme}://{shown_host}:{sv.port}/{frag}")
    if not is_loopback(sv.host):
        ip = _lan_ip() if sv.host in ("0.0.0.0", "::", "") else sv.host
        if ip:
            lines.append(f" LAN:     {scheme}://{ip}:{sv.port}/")
    if sv.auth:
        lines.append(f" Token:   {auth.token}")
        if auth.pairing_code:
            lines.append(f" Pairing code (single use, {sv.pairing_ttl_s // 60} min): {auth.pairing_code}")
    else:
        lines.append(" AUTH DISABLED -- anyone who can reach this port controls this computer")
    if host._hotkey:
        lines.append(f" PANIC hotkey: {cfg.control.panic_hotkey}  (action: {cfg.control.panic_action})")
    lines.append(f" Input: {host.input.name}{'  [VIEW-ONLY]' if not host.safety.control_allowed else ''}"
                 f"   Windows: {host.wm.name}   Transfers: {cfg.files_root if cfg.files.enabled else 'disabled'}")
    if not is_loopback(sv.host):
        lines.append(" WARNING: bound to a non-loopback address -- reachable from your network.")
        if not sv.tls_cert:
            lines.append("          Traffic (screen + keystrokes) is NOT encrypted. Use --tls-cert/--tls-key,")
            lines.append("          an SSH tunnel or a VPN on untrusted networks.")
    for w in platform_warnings():
        lines.append(" NOTE: " + w)
    lines.append(f" Terms: {REPO_URL}/blob/main/TERMS.md   Privacy: {REPO_URL}/blob/main/PRIVACY.md")
    lines.append(bar)
    print("\n".join(lines), flush=True)
    is_share = getattr(a, "share", False)
    share_base: str | None = None
    if is_share:
        share_base = _print_share_box(scheme, sv.port, auth, cfg, host, getattr(a, "add_firewall_rule", False),
                                      auto_firewall=not getattr(a, "no_firewall_rule", False))

    def new_code(code: str) -> None:
        print(f"\n[screenlink] >>> NEW PAIRING CODE: {code} <<<  (single use, valid {sv.pairing_ttl_s // 60} min;"
              " older codes no longer work)", flush=True)
        _set_console_title(f"ScreenLink - pairing code {code}")
        if share["base"]:
            print(f"[screenlink]     one-click link: {quick_link(share['base'], code)}", flush=True)
            host.set_share_info(url=quick_link(share["base"], code), code=code)
    auth.on_new_code = new_code
    share: dict[str, Any] = {"base": share_base}
    if is_share:
        ips = _lan_ips()
        host.set_share_info(url=quick_link(share_base, auth.pairing_code) if share_base else "",
                            code=auth.pairing_code, ttl_s=sv.pairing_ttl_s, port=sv.port,
                            ip=ips[0] if ips else None, base=share_base, others=ips[1:], network=_network_label())

    async def watch_network() -> None:
        """Follow LAN address changes (Wi-Fi switch, DHCP renewal, cable unplugged)."""
        while True:
            await asyncio.sleep(5)
            ips = await asyncio.get_running_loop().run_in_executor(None, _lan_ips)
            ip = ips[0] if ips else None
            base = f"{scheme}://{ip}:{sv.port}/" if ip else None
            if base == share["base"]:
                continue
            share["base"] = base
            if base:
                print(f"\n[screenlink] Network changed. New address: {base}\n"
                      f"[screenlink]     one-click link: {quick_link(base, auth.pairing_code)}", flush=True)
            else:
                print("\n[screenlink] Network disconnected: no Wi-Fi/LAN address. Waiting for it to come back...",
                      flush=True)
            label = await asyncio.get_running_loop().run_in_executor(None, _network_label)
            host.set_share_info(url=quick_link(base, auth.pairing_code) if base else "", ip=ip, base=base,
                                others=ips[1:], network=label if base else "disconnected")
    if auth.pairing_code:
        _set_console_title(f"ScreenLink - pairing code {auth.pairing_code}")

    def announce_stop() -> None:
        if host.cfg.control.panic_action == "exit":
            return
        print("\n[screenlink] EMERGENCY STOP: everyone was disconnected and nobody can connect, even with a "
              "new code.\n[screenlink] To share again: click 'Resume sharing' in the popup, or press Enter in "
              "this window.", flush=True)
    host.panic_hooks.append(announce_stop)

    def announce_resume() -> None:
        print("[screenlink] Sharing resumed." + (" Use the new pairing code below." if auth.pairing_enabled else ""),
              flush=True)
    host.resume_hooks.insert(0, announce_resume)  # before the server prints the fresh code
    _start_console_resume(host)

    async def renew_pairing_codes() -> None:
        """Keep exactly one valid code available: once a code is used or expires,
        print a fresh one, so sharing never needs a restart."""
        while True:
            await asyncio.sleep(2)
            if auth.pairing_enabled and auth.pairing_code is None:
                auth.new_pairing_code()

    async def main() -> None:
        runner = web.AppRunner(server.app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, sv.host, sv.port, ssl_context=ssl_context(sv.tls_cert, sv.tls_key))
        try:
            await site.start()
        except OSError as e:
            await runner.cleanup()
            raise SystemExit(f"cannot listen on {sv.host}:{sv.port}: {e}\n"
                             f"Is ScreenLink already running? Try another port with --port.") from None
        loop = asyncio.get_running_loop()
        background = [loop.create_task(renew_pairing_codes())]
        if is_share:
            background.append(loop.create_task(watch_network()))
        try:
            while True:
                await asyncio.sleep(3600)
        finally:
            for task in background:
                task.cancel()
            await runner.cleanup()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[screenlink] stopped")
    return 0


def _set_console_title(title: str) -> None:
    """Windows: show the current pairing code in the console window's title bar."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(title)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass


def _start_console_resume(host) -> None:
    """Pressing Enter in the host's terminal ends an emergency stop."""
    import threading
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive:
        return

    def loop() -> None:
        while True:
            try:
                line = sys.stdin.readline()
            except (OSError, ValueError):
                return
            if not line:
                return
            if host.safety.panicked:
                host.resume("Enter in the host terminal")

    threading.Thread(target=loop, name="screenlink-console-resume", daemon=True).start()


def cmd_monitors(a: argparse.Namespace) -> int:
    from .capture.grabber import create_grabber
    from .platform_utils import enable_dpi_awareness
    enable_dpi_awareness()
    g = create_grabber(a.capture_backend or "mss")
    for i, m in enumerate(g.monitors()):
        print(f"{i}: {m['width']}x{m['height']} at ({m['left']},{m['top']}){'  [all monitors]' if i == 0 else ''}")
    g.close()
    return 0


def cmd_windows(a: argparse.Namespace) -> int:
    from .control.windows_base import create_window_manager
    wm = create_window_manager("auto")
    for w in wm.list_windows():
        flags = "".join(c for c, on in (("F", w.focused), ("M", w.maximized), ("_", w.minimized)) if on)
        print(f"{w.id:>12}  {flags:3} mon{w.monitor or '?'} {w.width:>5}x{w.height:<5} @({w.x},{w.y})  "
              f"[{w.process}] {w.title[:70]}")
    return 0


def cmd_bench_local(a: argparse.Namespace) -> int:
    """Measure capture + scale + encode cost per frame and the max sustainable FPS
    on this machine, for each requested preset/FPS (no network involved)."""
    from .capture.grabber import SyntheticGrabber, create_grabber
    from .capture.pacer import FramePacer
    from .capture.pipeline import ClientEncoder
    from .capture.telemetry import RollingStat
    from .config import StreamConfig, apply_preset
    from .platform_utils import enable_dpi_awareness
    enable_dpi_awareness()
    g = SyntheticGrabber() if a.synthetic else create_grabber(a.capture_backend or "auto")
    rows = []
    for preset in a.presets:
        for fps in a.fps:
            s = StreamConfig(monitor=a.monitor, fps=fps)
            apply_preset(s, preset)
            enc = ClientEncoder()
            pacer = FramePacer(fps)
            cap, en, sizes = RollingStat(10_000), RollingStat(10_000), RollingStat(10_000)
            sent = unchanged = 0
            t_end = time.perf_counter() + a.seconds
            t_start = time.perf_counter()
            while time.perf_counter() < t_end:
                pacer.wait()
                f = g.grab(s.monitor, s.region)
                cap.add(f.capture_ms)
                ef = enc.encode(f, s, s.quality, s.scale)
                if ef is None:
                    unchanged += 1
                    continue
                en.add(ef.encode_ms)
                sizes.add(len(ef.payload))
                sent += 1
            dur = time.perf_counter() - t_start
            budget = 1000.0 / fps
            cost = cap.avg() + en.avg()
            rows.append({
                "preset": preset, "target_fps": fps,
                "achieved_fps": round((sent + unchanged) / dur, 1),
                "capture_ms_avg": round(cap.avg(), 2), "capture_ms_p95": round(cap.pct(95), 2),
                "encode_ms_avg": round(en.avg(), 2), "encode_ms_p95": round(en.pct(95), 2),
                "budget_ms": round(budget, 2), "headroom_pct": round(100 * (1 - cost / budget), 1),
                "avg_kb": round(sizes.avg() / 1024, 1), "mbps_at_target": round(sizes.avg() * 8 * fps / 1e6, 2),
                "unchanged_skipped": unchanged, "missed_ticks": pacer.missed_ticks,
            })
    g.close()
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        hdr = ("preset", "target_fps", "achieved_fps", "capture_ms_avg", "encode_ms_avg", "encode_ms_p95",
               "budget_ms", "headroom_pct", "avg_kb", "mbps_at_target", "unchanged_skipped")
        print("  ".join(f"{h:>14}" for h in hdr))
        for r in rows:
            print("  ".join(f"{r[h]!s:>14}" for h in hdr))
        print("\nheadroom < 0 means this preset cannot sustain that FPS here; lower scale/quality "
              "or use JPEG (see docs/TROUBLESHOOTING.md).")
    return 0


class _AboutAction(argparse.Action):
    """``--about``: print ABOUT_TEXT as written (argparse's version action would re-wrap it)."""

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        print(ABOUT_TEXT)
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="screenlink", description="Low-latency screen streaming + remote control")
    p.add_argument("--version", action="version", version=f"screenlink {__version__}")
    p.add_argument("--about", action=_AboutAction,
                   help="show license, terms, privacy and developer contact, then exit")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="run the host (default)")
    _add_serve_args(s)
    s.set_defaults(func=cmd_serve)

    sh = sub.add_parser("share", help="share with a friend on the same Wi-Fi (LAN) -- prints what to send them")
    _add_serve_args(sh)
    sh.add_argument("--add-firewall-rule", action="store_true",
                    help="Windows: open the port in the firewall for Private and Public networks "
                         "(asks for permission once)")
    sh.add_argument("--no-firewall-rule", action="store_true",
                    help="Windows: never change the firewall, even on a Public network")
    sh.set_defaults(func=cmd_serve, share=True, host="0.0.0.0")

    ab = sub.add_parser("about", help="version, license, terms, privacy and developer contact")
    ab.set_defaults(func=cmd_about)

    m = sub.add_parser("monitors", help="list monitors")
    m.add_argument("--capture-backend")
    m.set_defaults(func=cmd_monitors)
    w = sub.add_parser("windows", help="list windows")
    w.set_defaults(func=cmd_windows)

    b = sub.add_parser("bench-local", help="capture+encode benchmark (no network)")
    b.add_argument("--fps", type=float, nargs="+", default=[30, 60])
    b.add_argument("--presets", nargs="+", default=["ultra-low-latency", "balanced", "high-clarity"],
                   choices=list(PRESETS))
    b.add_argument("--seconds", type=float, default=5)
    b.add_argument("--monitor", type=int, default=1)
    b.add_argument("--capture-backend")
    b.add_argument("--synthetic", action="store_true")
    b.add_argument("--json", action="store_true")
    b.set_defaults(func=cmd_bench_local)

    from .client.py_client import add_client_parsers
    add_client_parsers(sub)
    return p


def _add_serve_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("-c", "--config", help="YAML/JSON config file")
    s.add_argument("--host", help="bind address (default 127.0.0.1; 0.0.0.0 for LAN)")
    s.add_argument("--port", type=int)
    s.add_argument("--fps", type=float, help="target FPS: 30, 60 or any cap 1..240")
    s.add_argument("--preset", choices=list(PRESETS))
    s.add_argument("--monitor", type=int, help="0=all monitors, 1..N")
    s.add_argument("--region", help="crop: left,top,width,height (relative to monitor)")
    s.add_argument("--scale", type=float, help="0.1..1.0 (1.0=100%%, 0.75, 0.5 ...)")
    s.add_argument("--width", type=int)
    s.add_argument("--height", type=int)
    s.add_argument("--quality", type=int)
    s.add_argument("--format", choices=["jpeg", "webp", "png"])
    s.add_argument("--capture-backend", choices=["auto", "mss", "dxcam", "synthetic"])
    s.add_argument("--synthetic", action="store_true", help="stream a synthetic test pattern")
    s.add_argument("--no-change-detect", action="store_true")
    s.add_argument("--no-auto-quality", action="store_true")
    s.add_argument("--token", help="fixed access token (default: random each start)")
    s.add_argument("--no-auth", action="store_true", help="disable auth (loopback only unless --allow-insecure-lan)")
    s.add_argument("--no-pairing", action="store_true")
    s.add_argument("--allow-insecure-lan", action="store_true")
    s.add_argument("--tls-cert")
    s.add_argument("--tls-key")
    s.add_argument("--view-only", action="store_true", help="start with input locked (toggle in UI)")
    s.add_argument("--no-input", action="store_true", help="hard-disable all input/window control")
    s.add_argument("--panic-hotkey", help="host hotkey (default ctrl+alt+shift+q; '' to disable)")
    s.add_argument("--panic-action", choices=["lock", "exit"])
    s.add_argument("--clipboard-sync", action="store_true")
    s.add_argument("--no-approval", action="store_true",
                   help="don't show the Allow/Deny popup (anyone with the code/token connects immediately)")
    s.add_argument("--banner", action="store_true",
                   help="show an always-on-top 'Sharing your screen' bar while someone is connected")
    s.add_argument("--no-files", action="store_true")
    s.add_argument("--files-root")
    s.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])


def cmd_about(a: argparse.Namespace) -> int:
    print(ABOUT_TEXT)
    return 0


def main(argv: list[str] | None = None) -> int:
    double_clicked = argv is None and is_frozen() and len(sys.argv) == 1
    argv = list(sys.argv[1:] if argv is None else argv)
    if double_clicked:
        argv = ["share"]  # ScreenLink.exe opened from Explorer: share on the LAN, with pairing code + Allow popup
    elif not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version", "--about")):
        argv = ["serve", *argv]
    try:
        args = build_parser().parse_args(argv)
        return args.func(args)
    except SystemExit as e:
        if not double_clicked:
            raise
        # keep the console window open so the message can be read before it closes
        if e.code not in (None, 0):
            print(e.code if isinstance(e.code, str) else f"ScreenLink exited with code {e.code}", file=sys.stderr)
        _pause_before_exit()
        return e.code if isinstance(e.code, int) else 1
    except Exception:
        if not double_clicked:
            raise
        import traceback
        traceback.print_exc()
        print(f"\nScreenLink stopped because of an error. Please report it: {REPO_URL}/issues", file=sys.stderr)
        _pause_before_exit()
        return 1


def _pause_before_exit() -> None:
    try:
        input("\nPress Enter to close this window...")
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    sys.exit(main())
