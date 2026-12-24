"""Streaming parser that normalises mixed-format log lines into records.

Supported record starts:

* JSON lines: ``{"ts": ..., "service": ..., "level": ..., "msg": ...}``
* nginx/combined access lines with optional ``rt=`` and ``svc=`` fields
* Python ``logging`` lines: ``YYYY-mm-dd HH:MM:SS,mmm LEVEL [service] message``

Any line that does not start a record (traceback frames, blank lines inside
a traceback, chained-exception banners) is attached to the previous record,
so multi-line tracebacks become a single record. The parser is a generator
and keeps only the record currently being assembled in memory.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Iterator, Optional

ACCESS_RE = re.compile(
    r'^(?P<ip>\d{1,3}(?:\.\d{1,3}){3}) \S+ \S+ \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>\S+)(?: (?P<proto>[^"]+))?" (?P<status>\d{3}) (?P<size>\d+|-)'
    r'(?: "(?P<ref>[^"]*)" "(?P<ua>[^"]*)")?(?P<rest>.*)$'
)
PYLOG_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[,.]\d{1,6})?) "
    r"(?P<level>[A-Z]+) \[(?P<service>[\w.-]+)\] (?P<msg>.*)$"
)
KV_RE = re.compile(r"(\w+)=(\S+)")
FRAME_RE = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>.+?)\s*$')

LEVEL_ALIASES = {"WARNING": "WARN", "CRITICAL": "FATAL", "ERR": "ERROR", "FATAL": "FATAL"}
ERROR_LEVELS = {"ERROR", "FATAL"}


@dataclass
class LogRecord:
    ts: datetime
    service: str
    level: str
    message: str
    fmt: str  # "json" | "access" | "pylog"
    status: Optional[int] = None
    latency_ms: Optional[float] = None
    method: Optional[str] = None
    path: Optional[str] = None
    extra_lines: list = field(default_factory=list)
    line_no: int = 0

    @property
    def traceback(self) -> Optional[str]:
        if not self.extra_lines:
            return None
        return "\n".join(self.extra_lines)

    @property
    def is_error(self) -> bool:
        if self.status is not None:
            return self.status >= 500
        return self.level in ERROR_LEVELS

    def to_dict(self) -> dict:
        return {"ts": self.ts.isoformat(), "service": self.service, "level": self.level,
                "message": self.message, "fmt": self.fmt, "status": self.status,
                "latency_ms": self.latency_ms, "method": self.method, "path": self.path,
                "traceback": self.traceback, "line_no": self.line_no}


@dataclass
class ParseStats:
    lines: int = 0
    records: int = 0
    continuation_lines: int = 0
    orphan_lines: int = 0
    by_format: dict = field(default_factory=dict)


def _norm_level(level: str) -> str:
    level = (level or "INFO").upper()
    return LEVEL_ALIASES.get(level, level)


def parse_iso(ts: str) -> datetime:
    ts = ts.strip().replace("Z", "+00:00")
    if "," in ts:
        ts = ts.replace(",", ".")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_json_line(line: str) -> Optional[LogRecord]:
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    ts = obj.get("ts") or obj.get("timestamp") or obj.get("time")
    msg = obj.get("msg") or obj.get("message")
    if ts is None or msg is None:
        return None
    try:
        dt = parse_iso(str(ts))
    except ValueError:
        return None
    return LogRecord(ts=dt, service=str(obj.get("service", "unknown")),
                     level=_norm_level(str(obj.get("level", "INFO"))), message=str(msg), fmt="json")


def parse_access_line(line: str) -> Optional[LogRecord]:
    m = ACCESS_RE.match(line)
    if not m:
        return None
    try:
        dt = datetime.strptime(m["ts"], "%d/%b/%Y:%H:%M:%S %z").astimezone(timezone.utc)
    except ValueError:
        return None
    kv = dict(KV_RE.findall(m["rest"] or ""))
    latency = None
    for key in ("rt", "request_time"):
        if key in kv:
            try:
                latency = float(kv[key]) * 1000.0
            except ValueError:
                pass
            break
    status = int(m["status"])
    level = "ERROR" if status >= 500 else ("WARN" if status >= 400 else "INFO")
    return LogRecord(ts=dt, service=kv.get("svc", "nginx"), level=level,
                     message=f"{m['method']} {m['path']}", fmt="access", status=status,
                     latency_ms=latency, method=m["method"], path=m["path"])


def parse_pylog_line(line: str) -> Optional[LogRecord]:
    m = PYLOG_RE.match(line)
    if not m:
        return None
    try:
        dt = parse_iso(m["ts"])
    except ValueError:
        return None
    return LogRecord(ts=dt, service=m["service"], level=_norm_level(m["level"]),
                     message=m["msg"], fmt="pylog")


def parse_record_start(line: str) -> Optional[LogRecord]:
    """Try to parse ``line`` as the first line of a record."""
    if not line:
        return None
    c = line[0]
    if c == "{":
        return parse_json_line(line)
    if c.isdigit():
        if line[:4].isdigit() and len(line) > 4 and line[4] == "-":
            return parse_pylog_line(line)
        return parse_access_line(line)
    return None


def iter_records(lines: Iterable[str], stats: Optional[ParseStats] = None) -> Iterator[LogRecord]:
    """Stream :class:`LogRecord` objects from an iterable of lines."""
    stats = stats if stats is not None else ParseStats()
    current: Optional[LogRecord] = None
    for n, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r\n")
        stats.lines += 1
        rec = parse_record_start(line)
        if rec is not None:
            if current is not None:
                yield _finish(current)
            rec.line_no = n
            current = rec
            stats.records += 1
            stats.by_format[rec.fmt] = stats.by_format.get(rec.fmt, 0) + 1
        elif current is not None:
            current.extra_lines.append(line)
            stats.continuation_lines += 1
        elif line.strip():
            stats.orphan_lines += 1
    if current is not None:
        yield _finish(current)


def _finish(rec: LogRecord) -> LogRecord:
    while rec.extra_lines and not rec.extra_lines[-1].strip():
        rec.extra_lines.pop()
    return rec


# ---------------------------------------------------------------- tracebacks


@dataclass
class ParsedTraceback:
    exc_type: str
    exc_message: str
    frames: list  # list of (file, line, func), outermost first
    chained: bool = False


def parse_traceback(text: Optional[str]) -> Optional[ParsedTraceback]:
    """Parse Python traceback text; uses the last (outermost-raised) exception."""
    if not text or "Traceback (most recent call last):" not in text:
        return None
    lines = text.split("\n")
    starts = [i for i, ln in enumerate(lines) if ln.strip() == "Traceback (most recent call last):"]
    block = lines[starts[-1] + 1:]
    frames = []
    exc_line = None
    for ln in block:
        fm = FRAME_RE.match(ln)
        if fm:
            frames.append((fm["file"], int(fm["line"]), fm["func"]))
        elif ln and not ln[0].isspace():
            exc_line = ln
    if exc_line is None:
        return None
    if ":" in exc_line:
        exc_type, msg = exc_line.split(":", 1)
    else:
        exc_type, msg = exc_line, ""
    return ParsedTraceback(exc_type.strip(), msg.strip(), frames, chained=len(starts) > 1)
