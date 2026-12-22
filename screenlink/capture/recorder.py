"""Snapshots, session recording, the recordings library and video export.

Each recording is a folder ``<recordings dir>/<id>/``::

    meta.json     name, status, created, duration, frames, size, width, height, quality
    video.mjpeg   concatenated JPEG frames (appended as they are captured)
    index.jsonl   one line per frame: {"o": byte offset, "n": length, "t": seconds into the recording}
    events.jsonl  telemetry for debugging lag: capture/encode ms, intervals, input, settings, lag guard
    export.mp4 / export.webm   optional, created on request

Design notes:

* Frames are appended and indexed as they arrive, so a crash or power loss leaves a
  playable recording; on the next start it is marked ``recovered``.
* Frames are only stored when the screen changed, so ``t`` is variable-rate; players
  show each frame until the next one's ``t``. A static desktop costs almost nothing.
* ``t`` excludes paused time.
* Disk space is checked before starting and every few seconds while recording.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator

from PIL import Image

from .encoder import encode_region
from .grabber import Frame
from .scaler import output_size, to_image
import builtins

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")

# name -> (scale, jpeg quality, max fps)
QUALITY_PRESETS: dict[str, tuple[float, int, int]] = {
    "low": (0.5, 55, 15),
    "balanced": (0.5, 70, 30),
    "high": (0.75, 82, 30),
    "ultra": (1.0, 92, 60),
}


class RecordingError(Exception):
    """A recording operation that can't be done (shown to the user as is)."""


def snapshot_png(frame: Frame, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"snapshot-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]}.png"
    to_image(frame.data, frame.width, frame.height).save(path, "PNG", compress_level=3)
    return path


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------

class RecordingStore:
    """The folder of recordings: list, look up, delete, clean up, recover."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def ensure(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def dir_for(self, rec_id: str) -> Path:
        """Folder of a recording. Only well-formed ids are accepted, so no path traversal."""
        if not isinstance(rec_id, str) or not ID_RE.match(rec_id):
            raise RecordingError("invalid recording id")
        d = self.root / rec_id
        if not (d / "meta.json").is_file():
            raise RecordingError("recording not found")
        return d

    def meta(self, rec_id: str) -> dict[str, Any]:
        return self._read_meta(self.dir_for(rec_id))

    @staticmethod
    def _read_meta(d: Path) -> dict[str, Any]:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        meta["id"] = d.name
        size = 0
        for f in d.iterdir():
            if f.is_file():
                size += f.stat().st_size
        meta["size"] = size
        meta["exports"] = sorted(f.name for f in d.glob("export.*") if f.suffix in (".mp4", ".webm"))
        return meta

    def list(self, query: str = "", sort: str = "newest") -> builtins.list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        out = []
        for d in self.root.iterdir():
            if d.is_dir() and ID_RE.match(d.name) and (d / "meta.json").is_file():
                try:
                    out.append(self._read_meta(d))
                except (OSError, ValueError) as e:
                    log.warning("skipping unreadable recording %s: %s", d.name, e)
        q = query.strip().lower()
        if q:
            out = [m for m in out if q in m.get("name", "").lower() or q in m["id"]]
        key: dict[str, Callable[[dict[str, Any]], Any]] = {
            "newest": lambda m: m.get("created", ""), "oldest": lambda m: m.get("created", ""),
            "longest": lambda m: m.get("duration", 0), "largest": lambda m: m["size"],
            "name": lambda m: m.get("name", "").lower()}
        if sort not in key:
            raise RecordingError(f"sort must be one of {', '.join(key)}")
        out.sort(key=key[sort], reverse=sort in ("newest", "longest", "largest"))
        return out

    def rename(self, rec_id: str, name: str) -> dict[str, Any]:
        d = self.dir_for(rec_id)
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        meta["name"] = name.strip()[:80] or meta.get("name", rec_id)
        _write_json_atomic(d / "meta.json", meta)
        return self._read_meta(d)

    def delete(self, rec_id: str) -> None:
        shutil.rmtree(self.dir_for(rec_id))

    def usage(self) -> dict[str, Any]:
        self.ensure()
        total = sum(f.stat().st_size for f in self.root.rglob("*") if f.is_file())
        du = shutil.disk_usage(self.root)
        return {"recordings_bytes": total, "disk_free_bytes": du.free, "disk_total_bytes": du.total,
                "count": len([d for d in self.root.iterdir() if d.is_dir() and ID_RE.match(d.name)])}

    def index(self, rec_id: str) -> builtins.list[dict[str, Any]]:
        return list(_read_index(self.dir_for(rec_id) / "index.jsonl"))

    def recover(self, active_id: str | None = None) -> builtins.list[str]:
        """Mark recordings left 'recording'/'paused' by a crash as 'recovered' (they stay playable)."""
        fixed: list[str] = []
        if not self.root.is_dir():
            return fixed
        for d in self.root.iterdir():
            if not (d.is_dir() and ID_RE.match(d.name)) or d.name == active_id:
                continue
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("status") in ("recording", "paused"):
                frames = list(_read_index(d / "index.jsonl"))
                meta.update(status="recovered", frames=len(frames),
                            duration=round(frames[-1]["t"], 3) if frames else 0.0)
                _write_json_atomic(d / "meta.json", meta)
                fixed.append(d.name)
        if fixed:
            log.warning("recovered %d interrupted recording(s): %s", len(fixed), ", ".join(fixed))
        return fixed

    def cleanup(self, retention_days: int, max_total_bytes: int, keep: str | None = None) -> builtins.list[str]:
        """Delete recordings older than ``retention_days`` (0 = never), then the oldest ones
        until the folder is under ``max_total_bytes`` (0 = no limit)."""
        removed: list[str] = []
        items = [m for m in self.list(sort="oldest") if m["id"] != keep]
        if retention_days > 0:
            cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
            for m in list(items):
                if m.get("created", "") < cutoff:
                    self.delete(m["id"])
                    removed.append(m["id"])
                    items.remove(m)
        if max_total_bytes > 0:
            total = sum(m["size"] for m in items)
            for m in items:
                if total <= max_total_bytes:
                    break
                self.delete(m["id"])
                removed.append(m["id"])
                total -= m["size"]
        if removed:
            log.info("recording cleanup removed %d recording(s)", len(removed))
        return removed


def _read_index(path: Path) -> Iterator[dict[str, Any]]:
    """Index entries; a half-written last line (crash) is ignored."""
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                break
            if isinstance(e, dict) and {"o", "n", "t"} <= e.keys():
                yield e


# ---------------------------------------------------------------------------
# Recorder
# ---------------------------------------------------------------------------

@dataclass
class _Limits:
    max_seconds: float
    min_free_bytes: int


class SessionRecorder:
    """Records the host screen into a :class:`RecordingStore` folder."""

    META_EVERY_S = 2.0

    def __init__(self, store: RecordingStore, min_free_mb: int = 500) -> None:
        self.store = store
        self.min_free_mb = min_free_mb
        self._task: asyncio.Task | None = None
        self._stop_requested = False
        self._video: io.BufferedWriter | None = None
        self._index: io.TextIOWrapper | None = None
        self._events: io.TextIOWrapper | None = None
        self.dir: Path | None = None
        self.meta: dict[str, Any] = {}
        self.frames = 0
        self._offset = 0
        self._active_s = 0.0           # recorded time, excluding pauses
        self._resumed_at = 0.0         # monotonic time of start/last resume
        self.paused = False
        self.on_change: Callable[[dict[str, Any]], None] | None = None   # status broadcasts

    # ---- state -----------------------------------------------------------
    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def path(self) -> Path | None:
        return self.dir

    def elapsed(self) -> float:
        if not self.active:
            return float(self.meta.get("duration", 0.0))
        return self._active_s + (0.0 if self.paused else time.monotonic() - self._resumed_at)

    def status(self) -> dict[str, Any]:
        return {"recording": self.active, "paused": self.paused if self.active else False,
                "id": self.meta.get("id") if self.active else None, "name": self.meta.get("name"),
                "elapsed": round(self.elapsed(), 2) if self.active else 0.0, "frames": self.frames,
                "quality": self.meta.get("quality"), "max_seconds": self.meta.get("max_seconds")}

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change(self.status())
            except Exception:  # a broken listener must never break recording
                log.exception("recording status listener failed")

    def log_event(self, kind: str, **data: Any) -> None:
        if self._events is not None:
            rec: dict[str, Any] = {"event": kind, "t": round(time.time(), 4)}
            rec.update(data)
            self._events.write(json.dumps(rec, default=str) + "\n")

    # ---- control ---------------------------------------------------------
    def start(self, capture, executor, quality: str = "balanced", fps: float | None = None,
              max_seconds: float = 1800.0, name: str = "") -> dict[str, Any]:
        if self.active:
            raise RecordingError("a recording is already running")
        if quality not in QUALITY_PRESETS:
            raise RecordingError(f"quality must be one of {', '.join(QUALITY_PRESETS)}")
        root = self.store.ensure()
        free = shutil.disk_usage(root).free
        if free < self.min_free_mb * 1024 * 1024:
            raise RecordingError(f"not enough disk space ({free // (1024 * 1024)} MB free, "
                                 f"need at least {self.min_free_mb} MB)")
        scale, jpeg_q, max_fps = QUALITY_PRESETS[quality]
        fps = min(float(fps or max_fps), float(capture.settings.fps), 60.0)
        now = datetime.now()
        rec_id = f"{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        d = root / rec_id
        d.mkdir()
        self.dir = d
        self.meta = {"id": rec_id, "name": name.strip()[:80] or f"Recording {now.strftime('%Y-%m-%d %H:%M')}",
                     "created": now.isoformat(timespec="seconds"), "status": "recording", "quality": quality,
                     "fps": fps, "scale": scale, "jpeg_quality": jpeg_q, "max_seconds": max_seconds,
                     "duration": 0.0, "frames": 0, "width": 0, "height": 0, "format": "mjpeg",
                     "monitor": capture.settings.monitor}
        _write_json_atomic(d / "meta.json", self.meta)
        self._video = open(d / "video.mjpeg", "wb")  # noqa: SIM115 - closed in _close()
        self._index = open(d / "index.jsonl", "w", encoding="utf-8")  # noqa: SIM115
        self._events = open(d / "events.jsonl", "w", encoding="utf-8")  # noqa: SIM115
        self.frames, self._offset, self._active_s = 0, 0, 0.0
        self.paused = False
        self._resumed_at = time.monotonic()
        self.log_event("start", fps=fps, quality=quality, monitor=capture.settings.monitor)
        limits = _Limits(max_seconds, self.min_free_mb * 1024 * 1024)
        self._task = asyncio.get_running_loop().create_task(self._run(capture, executor, scale, jpeg_q, fps, limits))
        log.warning("RECORDING started: %s (%s)", rec_id, quality)
        self._notify()
        return self.status()

    def pause(self) -> dict[str, Any]:
        if not self.active:
            raise RecordingError("not recording")
        if not self.paused:
            self._active_s += time.monotonic() - self._resumed_at
            self.paused = True
            self._set_status("paused")
            self.log_event("pause")
            self._notify()
        return self.status()

    def resume(self) -> dict[str, Any]:
        if not self.active:
            raise RecordingError("not recording")
        if self.paused:
            self._resumed_at = time.monotonic()
            self.paused = False
            self._set_status("recording")
            self.log_event("resume")
            self._notify()
        return self.status()

    async def stop(self, reason: str = "complete") -> dict[str, Any] | None:
        """Finish the recording. Returns its metadata (None if nothing was recording)."""
        if self._task is None:
            return None
        self._stop_reason = reason
        # The flag ends the loop even when the cancellation is lost: on Python 3.10,
        # asyncio.wait_for swallows a cancel that races with its inner wait finishing,
        # which happens all the time with frames arriving at 30-60 FPS.
        self._stop_requested = True
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):  # _run logs its own errors
            pass
        self._task = None
        meta = dict(self.meta)
        if self.dir is not None and self.dir.is_dir():
            meta = self.store._read_meta(self.dir)
        self._notify()
        return meta

    async def cancel(self) -> None:
        """Stop and delete the current recording."""
        d = self.dir
        await self.stop("cancelled")
        if d is not None and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            log.warning("RECORDING cancelled and deleted: %s", d.name)
        self.meta = {}

    # ---- internals ---------------------------------------------------------
    def _set_status(self, status: str) -> None:
        self.meta["status"] = status
        self._save_meta()

    def _save_meta(self) -> None:
        if self.dir is None:
            return
        self.meta.update(duration=round(self.elapsed(), 3), frames=self.frames)
        try:
            _write_json_atomic(self.dir / "meta.json", self.meta)
        except OSError as e:
            log.error("could not update recording metadata: %s", e)

    def _close(self, status: str) -> None:
        if self.paused:
            self.paused = False
        else:
            self._active_s += time.monotonic() - self._resumed_at
        self._resumed_at = time.monotonic()
        self.log_event("stop", frames=self.frames, status=status)
        for f in (self._video, self._index, self._events):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    log.exception("closing recording file failed")
        self._video = self._index = self._events = None
        self.meta.update(status=status, duration=round(self._active_s, 3), frames=self.frames)
        self._save_meta_final()

    def _save_meta_final(self) -> None:
        if self.dir is not None and self.dir.is_dir():
            try:
                _write_json_atomic(self.dir / "meta.json", self.meta)
            except OSError as e:
                log.error("could not finalize recording metadata: %s", e)

    async def _run(self, capture, executor, scale: float, jpeg_q: int, fps: float, limits: _Limits) -> None:
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        capture.slot.register(loop, ev)
        capture.subscribe()
        self._stop_reason = "complete"
        self._stop_requested = False
        last_v = capture.slot.version
        last_t = -1.0
        min_gap = 1.0 / fps
        next_meta = time.monotonic() + self.META_EVERY_S
        try:
            while not self._stop_requested:
                if self.elapsed() >= limits.max_seconds:
                    self._stop_reason = "complete (time limit)"
                    break
                try:
                    v, frame = await asyncio.wait_for(capture.slot.wait_newer(last_v, ev), 0.5)
                except asyncio.TimeoutError:
                    v, frame = last_v, None
                now = time.monotonic()
                if now >= next_meta:
                    next_meta = now + self.META_EVERY_S
                    self._save_meta()
                    if shutil.disk_usage(self.store.root).free < limits.min_free_bytes // 2:
                        log.error("RECORDING stopped: disk almost full")
                        self._stop_reason = "stopped (disk full)"
                        break
                if frame is None or self._stop_requested:
                    continue
                skipped = v - last_v - 1 if last_v else 0
                last_v = v
                if self.paused:
                    continue
                t = self.elapsed()
                if last_t >= 0 and t - last_t < min_gap * 0.9:
                    continue  # above the recording fps
                t0 = time.perf_counter()
                data, (w, h) = await loop.run_in_executor(executor, self._encode, frame, scale, jpeg_q)
                enc_ms = (time.perf_counter() - t0) * 1000.0
                if self._video is None or self._index is None or self._stop_requested:
                    break
                self._video.write(data)
                self._index.write(json.dumps({"o": self._offset, "n": len(data), "t": round(t, 4)}) + "\n")
                self._offset += len(data)
                if self.frames == 0:
                    self.meta.update(width=w, height=h)
                    self._video.flush()
                    self._index.flush()
                self.frames += 1
                interval = (t - last_t) * 1000.0 if last_t >= 0 else 0.0
                last_t = t
                self.log_event("frame", seq=frame.seq, capture_ms=round(frame.capture_ms, 2),
                               encode_ms=round(enc_ms, 2), interval_ms=round(interval, 2), skipped=skipped,
                               bytes=len(data))
        except asyncio.CancelledError:
            pass
        except OSError as e:
            log.error("RECORDING failed: %s", e)
            self._stop_reason = f"failed ({e.strerror or e})"
        finally:
            capture.unsubscribe()
            capture.slot.unregister(ev)
            self._close(getattr(self, "_stop_reason", "complete"))
            log.warning("RECORDING finished: %s, %d frames, %.1f s (%s)", self.meta.get("id"), self.frames,
                        self._active_s, self.meta.get("status"))
            if self.on_change is not None:
                loop.call_soon(self._notify)

    @staticmethod
    def _encode(frame: Frame, scale: float, quality: int) -> tuple[bytes, tuple[int, int]]:
        ow, oh = output_size(frame.width, frame.height, scale)
        return encode_region(frame.data, frame.width, frame.height, ow, oh, None, "jpeg", quality), (ow, oh)


# ---------------------------------------------------------------------------
# Export to a normal video file
# ---------------------------------------------------------------------------

_webm_ok: bool | None = None


def _opencv_can_write_webm() -> bool:
    """True when this OpenCV build can really encode VP8 WebM (the macOS wheel, for one,
    imports fine but has no VP8 writer). Probed once by writing a tiny file."""
    global _webm_ok
    if _webm_ok is None:
        _webm_ok = False
        try:
            import tempfile

            import cv2
            import numpy as np
            with tempfile.TemporaryDirectory() as d:
                path = str(Path(d) / "probe.webm")
                w = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"VP80"), 10, (32, 32))  # type: ignore[attr-defined]
                if w.isOpened():
                    w.write(np.zeros((32, 32, 3), np.uint8))
                    w.release()
                    _webm_ok = os.path.getsize(path) > 0
        except Exception:
            log.debug("OpenCV WebM probe failed", exc_info=True)
    return _webm_ok


def export_capabilities() -> dict[str, bool]:
    return {"mp4": shutil.which("ffmpeg") is not None, "webm": _opencv_can_write_webm()}


def export_video(rec_dir: Path, progress: Callable[[float], None] | None = None) -> Path:
    """Convert a recording to a constant-frame-rate video file that any player can open.

    Uses ffmpeg (H.264 MP4) when it is installed, else OpenCV (VP8 WebM). Runs in a
    worker thread; ``progress`` gets 0..1."""
    meta = json.loads((rec_dir / "meta.json").read_text(encoding="utf-8"))
    frames = list(_read_index(rec_dir / "index.jsonl"))
    if not frames:
        raise RecordingError("recording has no frames")
    fps = max(1.0, min(60.0, float(meta.get("fps", 30))))
    duration = max(frames[-1]["t"] + 1.0 / fps, 1.0 / fps)
    caps = export_capabilities()
    video = (rec_dir / "video.mjpeg").open("rb")

    def jpeg(i: int) -> bytes:
        video.seek(frames[i]["o"])
        return video.read(frames[i]["n"])

    first = Image.open(io.BytesIO(jpeg(0)))
    w, h = first.size
    w2, h2 = w - w % 2, h - h % 2          # H.264 / VP8 want even sizes
    total = int(duration * fps)
    tmp = rec_dir / ("export.part" + (".mp4" if caps["mp4"] else ".webm"))
    try:
        if caps["mp4"]:
            out = rec_dir / "export.mp4"
            cmd = [shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo",
                   "-pix_fmt", "rgb24", "-s", f"{w2}x{h2}", "-r", f"{fps:g}", "-i", "-", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

            stdin = proc.stdin
            if stdin is None:
                raise RecordingError("could not start ffmpeg")

            def write(rgb: bytes) -> None:
                stdin.write(rgb)

            def finish() -> None:
                stdin.close()
                err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                if proc.wait() != 0:
                    raise RecordingError(f"ffmpeg failed: {err.strip()[:300]}")
        elif caps["webm"]:
            import cv2
            import numpy as np
            out = rec_dir / "export.webm"
            fourcc = cv2.VideoWriter_fourcc(*"VP80")  # type: ignore[attr-defined]
            writer = cv2.VideoWriter(str(tmp), fourcc, fps, (w2, h2))
            if not writer.isOpened():
                raise RecordingError("OpenCV can't write WebM video on this system")

            def write(rgb: bytes) -> None:
                arr = np.frombuffer(rgb, np.uint8).reshape(h2, w2, 3)
                writer.write(cv2.cvtColor(arr, cv2.COLOR_RGB2BGR))

            def finish() -> None:
                writer.release()
        else:
            raise RecordingError("video export needs ffmpeg (MP4) or OpenCV (WebM): "
                                 "pip install opencv-python-headless, or install ffmpeg")
        cur, cached_i, cached = 0, -1, b""
        for k in range(total):
            t = k / fps
            while cur + 1 < len(frames) and frames[cur + 1]["t"] <= t:
                cur += 1
            if cur != cached_i:
                img = Image.open(io.BytesIO(jpeg(cur))).convert("RGB")
                if img.size != (w2, h2):
                    img = img.crop((0, 0, w2, h2)) if img.size == (w, h) else img.resize((w2, h2))
                cached, cached_i = img.tobytes(), cur
            write(cached)
            if progress is not None and k % 15 == 0:
                progress(k / total)
        finish()
        os.replace(tmp, out)
        if progress is not None:
            progress(1.0)
        return out
    finally:
        video.close()
        if tmp.exists():
            tmp.unlink(missing_ok=True)
