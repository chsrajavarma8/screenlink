"""Authentication: static access token + optional one-time 6-digit pairing code.

* The master token is generated with ``secrets.token_urlsafe(24)`` unless set
  in config, and compared in constant time.
* A pairing code can be typed on the controller instead of the long token. It
  is single-use, expires after ``pairing_ttl_s``, and is exchanged for a
  session token. Failed attempts are rate-limited per IP; too many failures
  overall rotate the code.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Callable


class RateLimiter:
    def __init__(self, max_events: int, window_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.max_events = max_events
        self.window_s = window_s
        self._clock = clock
        self._ev: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str) -> None:
        self._ev[key].append(self._clock())

    def blocked(self, key: str) -> bool:
        q = self._ev[key]
        cutoff = self._clock() - self.window_s
        while q and q[0] < cutoff:
            q.popleft()
        return len(q) >= self.max_events


class Authenticator:
    SESSION_TTL_S = 12 * 3600

    def __init__(self, enabled: bool = True, token: str | None = None, pairing: bool = True,
                 pairing_ttl_s: int = 300, clock: Callable[[], float] = time.monotonic) -> None:
        self.enabled = enabled
        self.token = token or secrets.token_urlsafe(24)
        self.pairing_enabled = pairing and enabled
        self.pairing_ttl_s = pairing_ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self._code: str | None = None
        self._code_expiry = 0.0
        self._global_failures = 0
        self.limiter = RateLimiter(5, 60.0, clock)
        self.on_new_code: Callable[[str], None] | None = None
        if self.pairing_enabled:
            self.new_pairing_code()

    # ---- pairing ------------------------------------------------------
    def new_pairing_code(self) -> str:
        with self._lock:
            self._code = f"{secrets.randbelow(10**6):06d}"
            self._code_expiry = self._clock() + self.pairing_ttl_s
            self._global_failures = 0
            code = self._code
        if self.on_new_code:
            self.on_new_code(code)
        return code

    @property
    def pairing_code(self) -> str | None:
        with self._lock:
            if self._code and self._clock() < self._code_expiry:
                return self._code
            return None

    def pair(self, code: str, remote: str) -> str | None:
        """Exchange a pairing code for a session token, or None."""
        if not self.pairing_enabled or self.limiter.blocked(remote):
            return None
        with self._lock:
            valid = (self._code is not None and self._clock() < self._code_expiry
                     and hmac.compare_digest(str(code).strip().encode(), self._code.encode()))
            if not valid:
                self._global_failures += 1
                rotate = self._global_failures >= 20
            else:
                self._code = None  # single use
                tok = secrets.token_urlsafe(24)
                self._sessions[tok] = self._clock() + self.SESSION_TTL_S
                return tok
        self.limiter.hit(remote)
        if rotate:
            self.new_pairing_code()
        return None

    # ---- tokens -------------------------------------------------------
    def check(self, token: str | None, remote: str = "?") -> bool:
        if not self.enabled:
            return True
        if not token or self.limiter.blocked(remote):
            return False
        if hmac.compare_digest(str(token).encode(), self.token.encode()):
            return True
        with self._lock:
            exp = self._sessions.get(str(token))
            if exp is not None and self._clock() < exp:
                return True
            self._sessions.pop(str(token), None)
        self.limiter.hit(remote)
        return False

    def is_master(self, token: str | None) -> bool:
        return bool(token) and hmac.compare_digest(str(token).encode(), self.token.encode())

    def revoke_sessions(self) -> None:
        with self._lock:
            self._sessions.clear()

    def revoke(self, token: str | None) -> bool:
        """Log out one pairing-issued token (the master token can't be revoked at runtime)."""
        with self._lock:
            return self._sessions.pop(str(token), None) is not None
