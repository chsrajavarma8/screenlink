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
