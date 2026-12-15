"""Configuration: dataclass tree loaded from defaults < YAML/JSON file < env < CLI.

Environment variables use the ``SCREENLINK_`` prefix and double underscores for
nesting, e.g. ``SCREENLINK_STREAM__FPS=60`` or ``SCREENLINK_SERVER__PORT=9000``.
"""
from __future__ import annotations

import dataclasses
import ipaddress
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------

PRESETS: dict[str, dict[str, Any]] = {
    # Smallest frames, aggressive drop-down. Best over Wi-Fi / weak LAN.
    "ultra-low-latency": {"format": "jpeg", "quality": 55, "scale": 0.5, "max_inflight": 1,
                          "change_detect": True, "auto_quality": True},
    # Sensible default for wired LAN / localhost.
    "balanced": {"format": "jpeg", "quality": 72, "scale": 0.75, "max_inflight": 2,
                 "change_detect": True, "auto_quality": True},
    # Text-crisp; needs bandwidth. WebP compresses better but encodes slower.
    # (JPEG >= q85 switches to 4:4:4 chroma, keeping coloured text sharp. WebP gives
    # ~30% smaller frames but costs 5-10x more CPU -- choose it manually for slow links.)
    "high-clarity": {"format": "jpeg", "quality": 90, "scale": 1.0, "max_inflight": 2,
                     "change_detect": True, "auto_quality": False},
}

VALID_FORMATS = ("jpeg", "webp", "png")


@dataclass
class StreamConfig:
    capture_backend: str = "auto"     # auto | mss | dxcam | synthetic
    fps: float = 30.0                 # target FPS (30 / 60 / custom cap 1..240)
    monitor: int = 1                  # mss index: 0 = all monitors, 1..N = single monitor
    region: list[int] | None = None  # [left, top, width, height] relative to the monitor
    scale: float = 0.75               # 0.1 .. 1.0 (ignored when width/height set)
    width: int | None = None       # custom output width (keeps aspect if height None)
    height: int | None = None
    format: str = "jpeg"
    quality: int = 72
    preset: str | None = "balanced"
    change_detect: bool = True        # skip unchanged frames + send dirty-rect patches
    keyframe_interval_s: float = 2.0  # force a full frame at least this often
    max_inflight: int = 2             # un-ACKed frames allowed per client (lag guard)
    auto_quality: bool = True         # step quality/scale down when over budget
    min_quality: int = 35
    min_scale: float = 0.25


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    token: str | None = None       # generated when None and auth enabled
    pairing: bool = True              # also print a short-lived 6-digit pairing code
    pairing_ttl_s: int = 300
    auth: bool = True
    allow_insecure_lan: bool = False  # required to run auth=False on a non-loopback bind
    max_clients: int = 4
    tls_cert: str | None = None
    tls_key: str | None = None
    allowed_origins: list[str] = field(default_factory=list)  # extra allowed WS origins
    trusted_proxies: list[str] = field(default_factory=list)  # proxy IPs/CIDRs whose forwarding headers are trusted


@dataclass
class ControlConfig:
    require_approval: bool = True     # Allow/Deny popup on the host for every new connection
    approve_local: bool = True        # connections from this same machine (127.0.0.1) skip the popup
    approval_timeout_s: int = 30      # unanswered popups are denied after this
    host_banner: bool = False         # optional always-on-top "screen is being shared" banner (--banner)
    input_enabled: bool = True        # False => permanent view-only
    view_only: bool = False           # start in view-only (toggleable)
    input_backend: str = "auto"       # auto | windows | pynput | null
    window_backend: str = "auto"      # auto | windows | linux | macos | null
    panic_hotkey: str = "ctrl+alt+shift+q"
    panic_action: str = "lock"        # lock (stop + lock all) | exit (terminate process)
    clipboard_sync: bool = False
    clipboard_direction: str = "both"  # both | host_to_client | client_to_host
    clipboard_max_bytes: int = 256 * 1024
    clipboard_poll_s: float = 0.5
    max_text_len: int = 10_000        # input.text limit


@dataclass
class FilesConfig:
    enabled: bool = True
    root: str = "~/ScreenLinkTransfers"   # sandbox for uploads/downloads
    max_file_bytes: int = 200 * 1024 * 1024
    chunk_bytes: int = 256 * 1024
    max_concurrent_uploads: int = 16      # open uploads in total
    max_uploads_per_session: int = 4


@dataclass
class RecordingConfig:
    enabled: bool = True
    dir: str = ""                    # empty = <data dir>/recordings
    default_quality: str = "balanced"  # low | balanced | high | ultra
    max_seconds: int = 3600          # longest single recording
    min_free_mb: int = 500           # refuse to start below this much free disk space
    max_total_mb: int = 10_240       # oldest recordings are deleted above this (0 = no limit)
    retention_days: int = 30         # recordings older than this are deleted (0 = keep forever)
    indicator: bool = True           # red "Recording" pill on the host screen while recording


@dataclass
class DataConfig:
    dir: str = "~/.screenlink"          # macros, layouts, recordings, snapshots


@dataclass
class Config:
    stream: StreamConfig = field(default_factory=StreamConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    files: FilesConfig = field(default_factory=FilesConfig)
    data: DataConfig = field(default_factory=DataConfig)
    recording: RecordingConfig = field(default_factory=RecordingConfig)
    log_level: str = "INFO"

    # -- helpers ---------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @property
    def data_dir(self) -> Path:
        p = Path(os.path.expanduser(self.data.dir))
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def recordings_dir(self) -> Path:
        if self.recording.dir:
            return Path(os.path.expanduser(self.recording.dir)).resolve()
        return self.data_dir / "recordings"

    @property
    def files_root(self) -> Path:
        p = Path(os.path.expanduser(self.files.root)).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p


# ---------------------------------------------------------------------------
# Loading / merging
# ---------------------------------------------------------------------------

def apply_preset(stream: StreamConfig, name: str) -> None:
    if name not in PRESETS:
        raise ValueError(f"unknown preset {name!r}; choose from {', '.join(PRESETS)}")
    for k, v in PRESETS[name].items():
        setattr(stream, k, v)
    stream.preset = name


def _coerce(value: Any, current: Any, ftype: Any) -> Any:
    """Coerce string values (env/CLI) to the type of the existing field."""
    if not isinstance(value, str):
        return value
    if isinstance(current, bool) or ftype in (bool, "bool"):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int) and not isinstance(current, bool):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, list) or (current is None and "list" in str(ftype)):
        s = value.strip()
        if s.startswith("["):
            return json.loads(s)
        parts = [p for p in s.split(",") if p.strip()]
        if "int" in str(ftype):
            return [int(p) for p in parts]
        return parts
    if current is None and "int" in str(ftype) and value.strip().lstrip("-").isdigit():
        return int(value)
    if value.lower() in ("none", "null", ""):
        return None
    return value


def merge_dict(obj: Any, data: dict[str, Any]) -> None:
    """Recursively merge a plain dict into a dataclass instance (validates keys)."""
    fields = {f.name: f for f in dataclasses.fields(obj)}
    for key, val in data.items():
        key = key.replace("-", "_")
        if key not in fields:
            raise ValueError(f"unknown config key {key!r} in {type(obj).__name__}")
        cur = getattr(obj, key)
        if dataclasses.is_dataclass(cur):
            if not isinstance(val, dict):
                raise ValueError(f"config section {key!r} must be a mapping")
            merge_dict(cur, val)
        else:
            setattr(obj, key, _coerce(val, cur, fields[key].type))


def load_file(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".yaml", ".yml"):
        import yaml  # optional dependency, only needed for YAML files
        return yaml.safe_load(text) or {}
    return json.loads(text)


def env_overrides(environ: dict[str, str] | None = None, prefix: str = "SCREENLINK_") -> dict[str, Any]:
    environ = dict(os.environ if environ is None else environ)
    out: dict[str, Any] = {}
    for k, v in environ.items():
        if not k.startswith(prefix) or k in (prefix + "CONFIG", prefix + "ENV_FILE"):
            continue
        path = k[len(prefix):].lower().split("__")
        node = out
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = v
    return out


def read_dotenv(path: str | Path) -> dict[str, str]:
    """Parse a ``.env`` file: ``KEY=value`` lines, ``#`` comments, optional ``export``
    prefix and quotes. Only ``SCREENLINK_*`` keys are returned; nothing is executed."""
    out: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return out
    for n, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError(f"{p}:{n}: expected KEY=value")
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        if key.startswith("SCREENLINK_"):
            out[key] = val
    return out


def load_config(path: str | None = None, cli: dict[str, Any] | None = None,
                environ: dict[str, str] | None = None) -> Config:
    cfg = Config()
    if environ is None:
        # .env (or SCREENLINK_ENV_FILE) fills in values; real environment variables win.
        environ = {**read_dotenv(os.environ.get("SCREENLINK_ENV_FILE", ".env")), **os.environ}
    environ = dict(environ)
    path = path or environ.get("SCREENLINK_CONFIG")
    layers: list[dict[str, Any]] = []
    if path:
        layers.append(load_file(path))
    layers.append(env_overrides(environ))
    if cli:
        layers.append(cli)
    for layer in layers:
        # A preset in a layer applies first so explicit keys in that layer win.
        preset = (layer.get("stream") or {}).get("preset")
        if preset:
            apply_preset(cfg.stream, preset)
        merge_dict(cfg, layer)
    validate(cfg)
    return cfg


def is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate(cfg: Config) -> None:
    s = cfg.stream
    if not (1 <= s.fps <= 240):
        raise ValueError("stream.fps must be within 1..240")
    if s.format not in VALID_FORMATS:
        raise ValueError(f"stream.format must be one of {VALID_FORMATS}")
    if not (1 <= s.quality <= 100):
        raise ValueError("stream.quality must be within 1..100")
    if not (0.05 <= s.scale <= 1.0):
        raise ValueError("stream.scale must be within 0.05..1.0")
    if s.region is not None and (len(s.region) != 4 or s.region[2] <= 0 or s.region[3] <= 0):
        raise ValueError("stream.region must be [left, top, width, height] with positive size")
    if s.max_inflight < 1:
        raise ValueError("stream.max_inflight must be >= 1")
    if cfg.control.panic_action not in ("lock", "exit"):
        raise ValueError("control.panic_action must be 'lock' or 'exit'")
    if cfg.control.clipboard_direction not in ("both", "host_to_client", "client_to_host"):
        raise ValueError("control.clipboard_direction invalid")
    sv = cfg.server
    if not sv.auth and not is_loopback(sv.host) and not sv.allow_insecure_lan:
        raise ValueError(
            "Refusing to run WITHOUT authentication on a non-loopback address "
            f"({sv.host}). Enable auth or pass --allow-insecure-lan if you really mean it.")
    if bool(sv.tls_cert) != bool(sv.tls_key):
        raise ValueError("server.tls_cert and server.tls_key must be given together")
    for entry in sv.trusted_proxies:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError as e:
            raise ValueError(f"server.trusted_proxies: invalid IP/CIDR {entry!r}") from e
    r = cfg.recording
    if r.default_quality not in ("low", "balanced", "high", "ultra"):
        raise ValueError("recording.default_quality must be low, balanced, high or ultra")
    if not (1 <= r.max_seconds <= 24 * 3600):
        raise ValueError("recording.max_seconds must be within 1..86400")
    for name in ("min_free_mb", "max_total_mb", "retention_days"):
        if getattr(r, name) < 0:
            raise ValueError(f"recording.{name} must be >= 0")
    if cfg.control.approval_timeout_s < 5 or cfg.control.approval_timeout_s > 600:
        raise ValueError("control.approval_timeout_s must be within 5..600")
