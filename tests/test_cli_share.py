import pytest

from screenlink.cli import _is_private_lan, _serve_overrides, build_parser
from screenlink.config import load_config
from screenlink.transport.auth import Authenticator


@pytest.mark.parametrize("ip,ok", [
    ("192.168.1.20", True), ("10.0.0.5", True), ("172.20.3.4", True),
    ("127.0.0.1", False), ("169.254.10.10", False), ("100.101.102.103", False),  # Tailscale/CGNAT
    ("8.8.8.8", False), ("not-an-ip", False),
])
def test_is_private_lan(ip, ok):
    assert _is_private_lan(ip) is ok


def test_share_command_binds_lan_with_auth_and_pairing():
    a = build_parser().parse_args(["share"])
    assert a.share is True and a.host == "0.0.0.0" and a.add_firewall_rule is False
    cfg = load_config(None, _serve_overrides(a), environ={})
    assert cfg.server.host == "0.0.0.0"
    assert cfg.server.auth and cfg.server.pairing  # never shares without a code


def test_share_accepts_serve_options():
    a = build_parser().parse_args(["share", "--view-only", "--fps", "60", "--port", "9000", "--add-firewall-rule"])
    cfg = load_config(None, _serve_overrides(a), environ={})
    assert cfg.control.view_only and cfg.stream.fps == 60 and cfg.server.port == 9000 and a.add_firewall_rule


def test_serve_still_defaults_to_loopback():
    a = build_parser().parse_args(["serve"])
    assert not getattr(a, "share", False)
    assert load_config(None, _serve_overrides(a), environ={}).server.host == "127.0.0.1"


def test_no_auth_share_refused():
    a = build_parser().parse_args(["share", "--no-auth"])
    with pytest.raises(ValueError, match="Refusing"):
        load_config(None, _serve_overrides(a), environ={})


def test_pairing_code_renewal_after_use(clock):
    auth = Authenticator(True, "tok", pairing=True, pairing_ttl_s=60, clock=clock)
    printed = []
    auth.on_new_code = printed.append
    assert auth.pair(auth.pairing_code, "192.168.1.9")
    assert auth.pairing_code is None          # used -> the server loop renews it
    code = auth.new_pairing_code()
    assert printed == [code] and auth.pairing_code == code
    clock.advance(61)
    assert auth.pairing_code is None          # expired -> renewed again


class _Done:
    def __init__(self, out="", code=0):
        self.stdout, self.returncode = out, code


def test_firewall_rule_must_cover_public(monkeypatch):
    from screenlink import cli
    monkeypatch.setattr(cli, "_netsh", lambda *a: _Done("Rule Name: ScreenLink-TCP-8765\nProfiles:  Private\n"))
    assert cli._firewall_rule_ok(8765) is False
    monkeypatch.setattr(cli, "_netsh", lambda *a: _Done("Rule Name: ScreenLink-TCP-8765\nProfiles:  Private,Public\n"))
    assert cli._firewall_rule_ok(8765) is True
    monkeypatch.setattr(cli, "_netsh", lambda *a: _Done("No rules match the specified criteria.", 1))
    assert cli._firewall_rule_ok(8765) is False


def test_add_firewall_rule_as_admin_opens_private_and_public(monkeypatch):
    from screenlink import cli
    calls, state = [], {"added": False}

    def netsh(*a):
        calls.append(a)
        if a[:2] == ("firewall", "add"):
            state["added"] = True
        if a[:2] == ("firewall", "show"):
            return _Done("Profiles: Private,Public\n") if state["added"] else _Done("", 1)
        return _Done()

    monkeypatch.setattr(cli, "_netsh", netsh)
    monkeypatch.setattr(cli, "_is_windows_admin", lambda: True)
    assert "Private and Public" in cli._add_windows_firewall_rule(8765)
    add = next(c for c in calls if c[:2] == ("firewall", "add"))
    assert "profile=private,public" in add and "localport=8765" in add and "name=ScreenLink-TCP-8765" in add


def test_public_inbound_block_detected(monkeypatch):
    from screenlink import cli
    monkeypatch.setattr(cli, "_netsh", lambda *a: _Done("Firewall Policy   BlockInboundAlways,AllowOutbound\n"))
    assert cli._public_inbound_blocked() is True
    monkeypatch.setattr(cli, "_netsh", lambda *a: _Done("Firewall Policy   BlockInbound,AllowOutbound\n"))
    assert cli._public_inbound_blocked() is False


def test_share_has_no_firewall_rule_flag():
    assert build_parser().parse_args(["share", "--no-firewall-rule"]).no_firewall_rule is True


def test_quick_link_puts_code_in_fragment():
    from screenlink.cli import quick_link
    assert quick_link("http://192.168.1.5:8765/", "012345") == "http://192.168.1.5:8765/#code=012345"
    assert quick_link("http://192.168.1.5:8765/", None) == "http://192.168.1.5:8765/"


def test_host_forwards_share_info_to_ui(cfg):
    from screenlink.host import make_synthetic_host

    class UI:
        def __init__(self):
            self.calls = []

        def set_share(self, **kw):
            self.calls.append(kw)

    h = make_synthetic_host(cfg)
    h.set_share_info(url="http://x/#code=111111", code="111111", ttl_s=300, ip="192.168.1.5", port=8765)
    assert h.share_info["code"] == "111111" and h.share_info["ip"] == "192.168.1.5"  # stored before the UI exists
    h.ui = UI()
    h.set_share_info(url="http://x/#code=222222", code="222222")   # partial update keeps the other keys
    assert h.ui.calls[-1]["code"] == "222222" and h.ui.calls[-1]["ip"] == "192.168.1.5"
    assert h.ui.calls[-1]["port"] == 8765
