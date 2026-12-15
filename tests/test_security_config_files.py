import base64
import hashlib

import pytest

from screenlink.config import PRESETS, load_config
from screenlink.control.files import FileTransfers, TransferError, safe_join, sanitize_name
from screenlink.transport.auth import Authenticator, RateLimiter
from screenlink.transport.protocol import HEADER_SIZE, FrameHeader, pack_frame, unpack_frame


# ---------------------------------------------------------------- protocol
def test_frame_roundtrip():
    h = FrameHeader(1, 2, 123456, 1700000000.125, 3.5, 7.25, 16, 32, 64, 48, 1280, 720)
    buf = pack_frame(h, b"payload")
    assert len(buf) == HEADER_SIZE + 7 and HEADER_SIZE == 40
    h2, p = unpack_frame(buf)
    assert p == b"payload" and h2.seq == 123456 and h2.ts == 1700000000.125
    assert (h2.x, h2.y, h2.w, h2.h, h2.full_w, h2.full_h) == (16, 32, 64, 48, 1280, 720)
    with pytest.raises(ValueError):
        unpack_frame(b"XXXX" + buf[4:])
    with pytest.raises(ValueError):
        unpack_frame(buf[:10])


# ---------------------------------------------------------------- auth
def test_token_auth(clock):
    a = Authenticator(True, "secret-token", pairing=False, clock=clock)
    assert a.check("secret-token", "1.2.3.4")
    assert not a.check("wrong", "1.2.3.4")
    assert not a.check(None, "1.2.3.4")
    assert Authenticator(False).check(None)


def test_auth_rate_limit_blocks_even_correct_token(clock):
    a = Authenticator(True, "tok", pairing=False, clock=clock)
    for _ in range(5):
        a.check("bad", "9.9.9.9")
    assert not a.check("tok", "9.9.9.9")    # locked out for the window
    assert a.check("tok", "8.8.8.8")        # per-IP
    clock.advance(61)
    assert a.check("tok", "9.9.9.9")


def test_pairing_single_use_and_expiry(clock):
    a = Authenticator(True, "tok", pairing=True, pairing_ttl_s=60, clock=clock)
    code = a.pairing_code
    assert code and len(code) == 6
    tok = a.pair(code, "1.1.1.1")
    assert tok and a.check(tok, "1.1.1.1")
    assert a.pair(code, "1.1.1.1") is None   # single use
    code2 = a.new_pairing_code()
    clock.advance(61)
    assert a.pair(code2, "2.2.2.2") is None  # expired
    a.revoke_sessions()
    assert not a.check(tok, "1.1.1.1")


def test_pairing_brute_force_rotates_code(clock):
    a = Authenticator(True, "tok", pairing=True, clock=clock)
    first = a.pairing_code
    seen = []
    a.on_new_code = seen.append
    for i in range(20):
        a.pair("000000" if first != "000000" else "111111", f"10.0.0.{i}")
    assert seen and a.pairing_code != first


def test_rate_limiter(clock):
    r = RateLimiter(2, 10, clock)
    r.hit("a")
    r.hit("a")
    assert r.blocked("a") and not r.blocked("b")
    clock.advance(11)
    assert not r.blocked("a")


# ---------------------------------------------------------------- config
def test_presets_and_layering(tmp_path):
    f = tmp_path / "c.json"
    f.write_text('{"stream": {"preset": "high-clarity", "fps": 60}, "server": {"port": 9000}}')
    cfg = load_config(str(f), cli={"stream": {"quality": 77}},
                      environ={"SCREENLINK_SERVER__PORT": "9100", "SCREENLINK_STREAM__CHANGE_DETECT": "false"})
    assert cfg.stream.format == PRESETS["high-clarity"]["format"]
    assert cfg.stream.fps == 60 and cfg.stream.quality == 77
    assert cfg.server.port == 9100 and cfg.stream.change_detect is False


def test_yaml_config(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("stream:\n  fps: 45\n  region: [0, 0, 800, 600]\ncontrol:\n  view_only: true\n")
    cfg = load_config(str(f), environ={})
    assert cfg.stream.fps == 45 and cfg.stream.region == [0, 0, 800, 600] and cfg.control.view_only


def test_env_list_value():
    cfg = load_config(None, environ={"SCREENLINK_STREAM__REGION": "10,20,300,200"})
    assert cfg.stream.region == [10, 20, 300, 200]


@pytest.mark.parametrize("over,msg", [
    ({"server": {"auth": False, "host": "0.0.0.0"}}, "Refusing"),
    ({"stream": {"fps": 0}}, "fps"),
    ({"stream": {"format": "gif"}}, "format"),
    ({"stream": {"nope": 1}}, "unknown config key"),
    ({"server": {"tls_cert": "a.pem"}}, "together"),
    ({"server": {"trusted_proxies": ["not-an-ip"]}}, "trusted_proxies"),
])
def test_config_validation(over, msg):
    with pytest.raises(ValueError, match=msg):
        load_config(None, over, environ={})


def test_trusted_proxies_config_valid():
    cfg = load_config(None, {"server": {"trusted_proxies": ["127.0.0.1", "::1", "10.0.0.0/8"]}}, environ={})
    assert cfg.server.trusted_proxies == ["127.0.0.1", "::1", "10.0.0.0/8"]


def test_no_auth_allowed_on_loopback_or_with_explicit_flag():
    assert load_config(None, {"server": {"auth": False}}, environ={}).server.auth is False
    load_config(None, {"server": {"auth": False, "host": "0.0.0.0", "allow_insecure_lan": True}}, environ={})


# ---------------------------------------------------------------- files
@pytest.mark.parametrize("bad", ["../x", "a/../../x", "/etc/passwd", "C:/Windows", "C:\\Windows", "a\x00b"])
def test_safe_join_rejects_escape(tmp_path, bad):
    with pytest.raises(TransferError):
        safe_join(tmp_path, bad)


def test_safe_join_ok(tmp_path):
    assert safe_join(tmp_path, "sub/dir") == (tmp_path / "sub" / "dir").resolve()
    assert safe_join(tmp_path, "") == tmp_path.resolve()


def test_sanitize_name():
    assert sanitize_name("../../evil.txt") == "evil.txt"
    assert sanitize_name("a<b>c?.txt") == "a_b_c_.txt"
    assert sanitize_name("CON.txt") == "_CON.txt"
    with pytest.raises(TransferError):
        sanitize_name("..")


def test_upload_download_roundtrip(tmp_path):
    ft = FileTransfers(tmp_path, max_bytes=1_000_000, chunk_bytes=1000)
    data = bytes(range(256)) * 10
    b = ft.begin_upload("data.bin", len(data))
    for seq, off in enumerate(range(0, len(data), 1000)):
        prog = ft.chunk(b["id"], seq, base64.b64encode(data[off:off + 1000]).decode())
    assert prog["progress"] == 1.0
    r = ft.end_upload(b["id"], hashlib.sha256(data).hexdigest())
    assert r["path"] == "data.bin" and (tmp_path / "data.bin").read_bytes() == data
    assert b"".join(ft.iter_chunks(ft.stat_download("data.bin"))) == data
    # same name again -> no overwrite
    b2 = ft.begin_upload("data.bin", 1)
    assert b2["path"] == "data (1).bin"
    ft.abort(b2["id"])
    assert [e["name"] for e in ft.list("")] == ["data.bin"]


def test_upload_errors(tmp_path):
    ft = FileTransfers(tmp_path, max_bytes=10)
    with pytest.raises(TransferError, match="too large"):
        ft.begin_upload("x", 11)
    b = ft.begin_upload("x", 4)
    with pytest.raises(TransferError, match="out-of-order"):
        ft.chunk(b["id"], 1, base64.b64encode(b"ab").decode())
    b = ft.begin_upload("y", 2)
    ft.chunk(b["id"], 0, base64.b64encode(b"ab").decode())
    with pytest.raises(TransferError, match="sha256"):
        ft.end_upload(b["id"], "0" * 64)
    assert not list(tmp_path.glob("*.part"))


def test_dotenv_reader_and_precedence(tmp_path, monkeypatch):
    from screenlink.config import load_config, read_dotenv
    env = tmp_path / ".env"
    env.write_text('# comment\nexport SCREENLINK_STREAM__FPS=45\nSCREENLINK_SERVER__PORT="9001"\n'
                   "SCREENLINK_RECORDING__RETENTION_DAYS=7  # a week\nOTHER_SECRET=ignored\n\n", encoding="utf-8")
    assert read_dotenv(env) == {"SCREENLINK_STREAM__FPS": "45", "SCREENLINK_SERVER__PORT": "9001",
                                "SCREENLINK_RECORDING__RETENTION_DAYS": "7"}
    for k in list(__import__("os").environ):
        if k.startswith("SCREENLINK_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("SCREENLINK_ENV_FILE", str(env))
    monkeypatch.setenv("SCREENLINK_SERVER__PORT", "9100")        # real env beats .env
    cfg = load_config()
    assert cfg.stream.fps == 45 and cfg.server.port == 9100 and cfg.recording.retention_days == 7
    bad = tmp_path / "bad.env"
    bad.write_text("SCREENLINK_NOPE__X=1\n", encoding="utf-8")
    monkeypatch.setenv("SCREENLINK_ENV_FILE", str(bad))
    with pytest.raises(ValueError, match="unknown config key"):
        load_config()
