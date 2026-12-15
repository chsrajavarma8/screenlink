"""Chunked file transfer over the WebSocket control channel, sandboxed to one root.

Upload:   file.upload.begin {name, size} -> {id}
          file.upload.chunk {id, seq, data(base64)}  (server replies with progress)
          file.upload.end   {id, sha256?}            -> {path, bytes}
Download: file.download {path} -> server streams file.chunk messages + file.done
List:     file.list {path?}

Every path is resolved inside the transfer root; ``..``, absolute paths,
drive letters and symlinks escaping the root are rejected.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
import builtins

_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')


class TransferError(ValueError):
    pass


def safe_join(root: Path, rel: str) -> Path:
    """Resolve ``rel`` under ``root`` or raise TransferError."""
    if rel is None:
        rel = ""
    rel = str(rel).replace("\\", "/").strip()
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or "\x00" in rel:
        raise TransferError("absolute paths are not allowed")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise TransferError("'..' is not allowed")
    root = root.resolve()
    target = root.joinpath(*parts).resolve() if parts else root
    if target != root and root not in target.parents:
        raise TransferError("path escapes the transfer folder")
    return target


def sanitize_name(name: str) -> str:
    base = os.path.basename(str(name).replace("\\", "/"))
    base = _BAD_NAME.sub("_", base).strip(" .")
    if not base:
        raise TransferError("invalid file name")
    if base.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)),
                                      *(f"LPT{i}" for i in range(10))}:
        base = "_" + base
    return base[:200]


@dataclass
class Upload:
    id: str
    path: Path
    tmp: Path
    size: int
    received: int
    fh: Any
    sha: Any
    next_seq: int = 0
    started: float = 0.0
    overwrite: bool = False
    owner: Any = None


class FileTransfers:
    def __init__(self, root: Path, max_bytes: int = 200 * 1024 * 1024, chunk_bytes: int = 256 * 1024,
                 max_uploads: int = 16, max_uploads_per_owner: int = 4) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self.chunk_bytes = chunk_bytes
        self.max_uploads = max_uploads                    # open uploads in total (file handles, disk)
        self.max_uploads_per_owner = max_uploads_per_owner  # open uploads per connected session
        self._uploads: dict[str, Upload] = {}
        # begin/end run on executor threads: name reservation and the final rename must be atomic.
        self._lock = threading.Lock()

    # ---- upload -------------------------------------------------------
    def _taken(self, p: Path) -> bool:
        """A name is taken if it exists on disk or an upload in progress has reserved it."""
        return p.exists() or any(u.path == p for u in self._uploads.values())

    def _free_name(self, dest: Path) -> Path:
        stem, suf = dest.stem, dest.suffix
        n = 1
        while self._taken(dest):
            dest = dest.with_name(f"{stem} ({n}){suf}")
            n += 1
        return dest

    def begin_upload(self, name: str, size: int, subdir: str = "", overwrite: bool = False,
                     owner: Any = None) -> dict[str, Any]:
        if size < 0 or size > self.max_bytes:
            raise TransferError(f"file too large (limit {self.max_bytes} bytes)")
        folder = safe_join(self.root, subdir)
        folder.mkdir(parents=True, exist_ok=True)
        base = folder / sanitize_name(name)
        with self._lock:
            if len(self._uploads) >= self.max_uploads:
                raise TransferError(f"too many uploads in progress (limit {self.max_uploads})")
            if owner is not None and sum(u.owner is owner for u in self._uploads.values()) \
                    >= self.max_uploads_per_owner:
                raise TransferError(f"too many uploads in progress for this session "
                                    f"(limit {self.max_uploads_per_owner})")
            dest = base
            if not overwrite or any(u.path == dest for u in self._uploads.values()):
                # Two uploads may never target the same final name, even with overwrite.
                dest = self._free_name(base)
            uid = secrets.token_hex(8)
            tmp = dest.with_name(dest.name + f".{uid}.part")
            fh = open(tmp, "wb")  # noqa: SIM115 - stays open across chunks; closed in end_upload()/abort()
            self._uploads[uid] = Upload(uid, dest, tmp, int(size), 0, fh, hashlib.sha256(), 0,
                                        time.monotonic(), bool(overwrite), owner)
        return {"id": uid, "path": str(dest.relative_to(self.root)), "chunk_bytes": self.chunk_bytes}

    def owned_by(self, owner: Any) -> builtins.list[str]:
        with self._lock:
            return [u.id for u in self._uploads.values() if u.owner is owner]

    def chunk(self, uid: str, seq: int, data_b64: str) -> dict[str, Any]:
        up = self._uploads.get(uid)
        if up is None:
            raise TransferError("unknown upload id")
        if seq != up.next_seq:
            self.abort(uid)
            raise TransferError(f"out-of-order chunk {seq} (expected {up.next_seq})")
        try:
            data = base64.b64decode(data_b64, validate=True)
        except Exception:
            self.abort(uid)
            raise TransferError("chunk is not valid base64") from None
        if up.received + len(data) > up.size:
            self.abort(uid)
            raise TransferError("more data than announced size")
        up.fh.write(data)
        up.sha.update(data)
        up.received += len(data)
        up.next_seq += 1
        return {"id": uid, "received": up.received, "size": up.size,
                "progress": round(up.received / up.size, 4) if up.size else 1.0}

    def end_upload(self, uid: str, sha256: str | None = None) -> dict[str, Any]:
        with self._lock:
            up = self._uploads.pop(uid, None)
        if up is None:
            raise TransferError("unknown upload id")
        up.fh.close()
        if up.received != up.size:
            up.tmp.unlink(missing_ok=True)
            raise TransferError(f"incomplete upload ({up.received}/{up.size} bytes)")
        digest = up.sha.hexdigest()
        if sha256 and sha256.lower() != digest:
            up.tmp.unlink(missing_ok=True)
            raise TransferError("sha256 mismatch")
        with self._lock:
            if not up.overwrite and up.path.exists():
                # Something else created this name since begin_upload (another tool, a file
                # manager...): never replace it silently, pick the next free name instead.
                up.path = self._free_name(up.path)
            os.replace(up.tmp, up.path)
        dt = max(1e-6, time.monotonic() - up.started)
        return {"path": str(up.path.relative_to(self.root)), "bytes": up.received, "sha256": digest,
                "mbps": round(up.received * 8 / dt / 1e6, 2)}

    def abort(self, uid: str) -> None:
        with self._lock:
            up = self._uploads.pop(uid, None)
        if up:
            up.fh.close()
            up.tmp.unlink(missing_ok=True)

    def abort_all(self) -> None:
        for uid in list(self._uploads):
            self.abort(uid)

    # ---- download / list ----------------------------------------------
    def stat_download(self, rel: str) -> Path:
        p = safe_join(self.root, rel)
        if not p.is_file():
            raise TransferError("file not found")
        if p.stat().st_size > self.max_bytes:
            raise TransferError("file too large")
        return p

    def iter_chunks(self, p: Path) -> Iterator[bytes]:
        with open(p, "rb") as f:
            while True:
                b = f.read(self.chunk_bytes)
                if not b:
                    return
                yield b

    def list(self, rel: str = "") -> builtins.list[dict[str, Any]]:
        d = safe_join(self.root, rel)
        if not d.is_dir():
            raise TransferError("not a folder")
        out = []
        for e in sorted(d.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
            if e.name.endswith(".part"):
                continue
            st = e.stat()
            out.append({"name": e.name, "dir": e.is_dir(), "size": st.st_size if e.is_file() else 0,
                        "mtime": int(st.st_mtime), "path": str(e.relative_to(self.root)).replace("\\", "/")})
        return out
