"""Group Python tracebacks into error clusters by a normalised signature.

Signature = exception type + the innermost ``k`` frames as ``file:function``.
Line numbers are dropped (they change on every deploy), outer wrapper frames
are ignored (only the innermost frames identify where it broke) and the
exception message is masked for display only.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .drain import mask
from .parser import ParsedTraceback, parse_traceback


def signature(tb: ParsedTraceback, k: int = 2) -> str:
    frames = [f"{os.path.basename(f)}:{func}" for f, _, func in tb.frames[-k:]] if k > 0 else []
    return tb.exc_type + "|" + ">".join(frames)


def signature_id(sig: str) -> str:
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:10]


@dataclass
class ErrorCluster:
    sig_id: str
    signature: str
    exc_type: str
    top_frame: str
    count: int = 0
    services: dict = field(default_factory=dict)
    messages: dict = field(default_factory=dict)
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None
    minutes: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        top_msg = max(self.messages.items(), key=lambda kv: kv[1])[0] if self.messages else ""
        return {"sig_id": self.sig_id, "signature": self.signature, "exc_type": self.exc_type,
                "top_frame": self.top_frame, "count": self.count, "services": dict(self.services),
                "example_message": top_msg,
                "first_seen": self.first_seen.isoformat() if self.first_seen else None,
                "last_seen": self.last_seen.isoformat() if self.last_seen else None}


class ErrorClusterer:
    def __init__(self, k: int = 2):
        self.k = k
        self.clusters: dict = {}

    def add(self, text: Optional[str], service: str = "", ts: Optional[datetime] = None) -> Optional[ErrorCluster]:
        tb = parse_traceback(text)
        if tb is None:
            return None
        sig = signature(tb, self.k)
        sid = signature_id(sig)
        c = self.clusters.get(sid)
        if c is None:
            top = f"{os.path.basename(tb.frames[-1][0])}:{tb.frames[-1][2]}" if tb.frames else "?"
            c = ErrorCluster(sid, sig, tb.exc_type, top)
            self.clusters[sid] = c
        c.count += 1
        c.services[service] = c.services.get(service, 0) + 1
        m = mask(tb.exc_message)[:160]
        c.messages[m] = c.messages.get(m, 0) + 1
        if ts is not None:
            c.first_seen = ts if c.first_seen is None or ts < c.first_seen else c.first_seen
            c.last_seen = ts if c.last_seen is None or ts > c.last_seen else c.last_seen
            minute = ts.replace(second=0, microsecond=0)
            c.minutes[minute] = c.minutes.get(minute, 0) + 1
        return c

    def ranked(self) -> list:
        return sorted(self.clusters.values(), key=lambda c: -c.count)

    def in_window(self, start: datetime, end: datetime, top: int = 3) -> list:
        """Clusters with the most occurrences in [start, end)."""
        scored = []
        for c in self.clusters.values():
            n = sum(v for m, v in c.minutes.items() if start <= m < end)
            if n:
                scored.append((n, c))
        scored.sort(key=lambda x: -x[0])
        return [(c, n) for n, c in scored[:top]]
