"""Seeded synthetic log generator for a fictional multi-service SaaS stack.

Produces one interleaved log file mixing three formats:

* nginx-style access lines (``api-gateway``)
* JSON lines (``billing-svc``, ``notify-svc``)
* Python ``logging`` lines with multi-line tracebacks (``worker``)

Alongside the log it writes ground truth: the template id of every record
(``labels.csv``), the root-cause kind of every traceback, and the planted
incidents (``incidents.json``) so template mining and spike detection can
be scored.
"""
from __future__ import annotations

import csv
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

START = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------- incidents


@dataclass
class Incident:
    id: str
    name: str
    # service -> (start_minute, end_minute) inclusive-exclusive offsets from START
    windows: dict = field(default_factory=dict)

    def to_json(self, start: datetime) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "services": {
                svc: {
                    "start": (start + timedelta(minutes=a)).isoformat(),
                    "end": (start + timedelta(minutes=b)).isoformat(),
                }
                for svc, (a, b) in self.windows.items()
            },
        }


INCIDENTS = [
    Incident("INC-1", "Primary database outage",
             {"billing-svc": (40, 50), "worker": (41, 50), "api-gateway": (41, 51)}),
    Incident("INC-2", "PDF render service timeouts", {"worker": (95, 102)}),
    Incident("INC-3", "Bad deploy: missing template variables",
             {"worker": (140, 152), "notify-svc": (141, 152)}),
    Incident("INC-4", "Gateway upstream 503 burst", {"api-gateway": (180, 184)}),
    Incident("INC-5", "Notification provider rate limiting", {"notify-svc": (205, 214)}),
    Incident("INC-6", "Partial payment-processor degradation", {"billing-svc": (225, 231)}),
]
# Short non-incident error blips (minute, service, n_errors): noise a good detector should mostly ignore.
BLIPS = [(70, "billing-svc", 2), (128, "notify-svc", 2), (163, "worker", 2), (196, "billing-svc", 3)]
# A benign traffic surge: volume x3 but the error *rate* stays normal.
SURGE = (115, 125)

DURATION_MIN = 240

# ---------------------------------------------------------------- vocab
PARTNERS = ["northwind", "bluefin", "orchard", "lumen", "tidewater"]
TABLES = ["invoices", "ledger_entries", "accounts", "payments"]
QUEUES = ["default", "exports", "emails", "priority"]
NOTIFY_TEMPLATES = ["welcome_v2", "invoice_ready", "password_hint", "weekly_digest"]
MISSING_VARS = ["first_name", "plan_name", "due_date"]
ROUTES = [
    # (template id, method, path builder, weight, base latency median ms)
    ("gw_get_order", "GET", lambda r: f"/api/v1/orders/{r.integers(1000, 99999)}", 30, 45),
    ("gw_post_order", "POST", lambda r: "/api/v1/orders", 10, 120),
    ("gw_get_profile", "GET", lambda r: f"/api/v1/users/{r.integers(1, 50000)}/profile", 18, 35),
    ("gw_catalog", "GET", lambda r: f"/api/v1/catalog/items?page={r.integers(1, 40)}", 20, 60),
    ("gw_health", "GET", lambda r: "/health", 8, 2),
    ("gw_put_cart", "PUT", lambda r: f"/api/v1/carts/{_uuid(r)}", 8, 80),
    ("gw_del_cart_item", "DELETE", lambda r: f"/api/v1/carts/{_uuid(r)}/items/{r.integers(1, 30)}", 6, 50),
]
UAS = ["acme-web/3.2", "acme-ios/5.1", "acme-android/5.0", "partner-sdk/1.4"]

# Traceback kinds: name -> (exception type, frames (file, func, line options), message fn)
TB_KINDS = {
    "db_connect": ("ConnectionError",
                   [("app/pipeline.py", "run", (88, 91)), ("app/repo.py", "fetch_batch", (42,)),
                    ("app/db.py", "connect", (17, 19))],
                   lambda r: f"could not connect to db-primary:5432 after {r.integers(3, 6)} attempts"),
    "render_timeout": ("TimeoutError",
                       [("app/pipeline.py", "run", (88, 91)), ("app/render.py", "export_pdf", (130,)),
                        ("app/http.py", "post", (61, 64))],
                       lambda r: f"upstream render-svc timed out after {r.integers(20, 40)}s"),
    "missing_key": ("KeyError",
                    [("app/pipeline.py", "run", (88, 91)), ("app/transform.py", "normalize_row", (203, 207))],
                    lambda r: repr(str(r.choice(["customer_id", "plan_name", "due_date"])))),
    "config_key": ("KeyError",
                   [("app/main.py", "bootstrap", (12,)), ("app/config.py", "load", (33,))],
                   lambda r: repr(str(r.choice(["FEATURE_FLAGS", "REGION"])))),
    "div_zero": ("ZeroDivisionError",
                 [("app/pipeline.py", "run", (88, 91)), ("app/metrics.py", "ratio", (9,))],
                 lambda r: "division by zero"),
}
BACKGROUND_TB = ["missing_key", "config_key", "div_zero", "db_connect"]


def _uuid(r: np.random.Generator) -> str:
    return str(uuid.UUID(bytes=r.bytes(16), version=4))


def _hex(r: np.random.Generator, n: int = 16) -> str:
    return r.bytes(n // 2).hex()


# ---------------------------------------------------------------- events


@dataclass
class Event:
    ts: datetime
    service: str
    lines: list
    template: str
    is_error: bool
    tb_kind: str = ""


def _active(service: str, minute: int):
    for inc in INCIDENTS:
        w = inc.windows.get(service)
        if w and w[0] <= minute < w[1]:
            return inc.id
    return None


def _fmt_json(ts, service, level, msg) -> str:
    return json.dumps({"ts": ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z",
                       "service": service, "level": level, "msg": msg})


def _fmt_py(ts, level, msg) -> str:
    return ts.strftime("%Y-%m-%d %H:%M:%S,") + f"{ts.microsecond // 1000:03d} {level} [worker] {msg}"


def _fmt_access(r, ts, method, path, status, latency_ms) -> str:
    ip = f"10.{r.integers(0, 4)}.{r.integers(0, 255)}.{r.integers(1, 255)}"
    stamp = ts.strftime("%d/%b/%Y:%H:%M:%S +0000")
    size = int(r.integers(200, 9000)) if status < 400 else int(r.integers(100, 400))
    ua = UAS[int(r.integers(0, len(UAS)))]
    return (f'{ip} - - [{stamp}] "{method} {path} HTTP/1.1" {status} {size} "-" "{ua}" '
            f"rt={latency_ms / 1000:.3f} svc=api-gateway")


def _traceback(r, kind: str, wrapper: bool) -> list:
    exc, frames, msg = TB_KINDS[kind]
    out = ["Traceback (most recent call last):"]
    if wrapper:  # an extra outer frame (retry wrapper) - must not change the signature
        out += ['  File "app/retry.py", line 27, in with_retry', "    return fn(*args, **kwargs)"]
    for f, func, lines in frames:
        ln = int(lines[int(r.integers(0, len(lines)))])
        out += [f'  File "{f}", line {ln}, in {func}', f"    result = {func}(payload)"]
    if kind == "db_connect" and r.random() < 0.5:  # chained exception variant
        out += ["OSError: [Errno 111] Connection refused", "",
                "The above exception was the direct cause of the following exception:", "",
                "Traceback (most recent call last):"]
        for f, func, lines in frames:
            out += [f'  File "{f}", line {lines[0]}, in {func}', f"    result = {func}(payload)"]
    out.append(f"{exc}: {msg(r)}")
    return out


def _gateway(r, ts, minute):
    rid, method, pathf, _, med = ROUTES[int(r.choice(len(ROUTES), p=_route_p))]
    inc = _active("api-gateway", minute)
    lat = float(r.lognormal(np.log(med), 0.45))
    status = 200 if method != "POST" else 201
    roll = r.random()
    if inc == "INC-1" and rid in ("gw_get_order", "gw_post_order", "gw_put_cart"):
        lat *= 6
        if roll < 0.55:
            status = int(r.choice([502, 504]))
    elif inc == "INC-4":
        if roll < 0.35:
            status, lat = 503, float(r.uniform(1, 5))
    elif roll < 0.012:
        status = int(r.choice([500, 502]))
    elif roll < 0.05:
        status = 404
    elif roll < 0.12 and method == "GET":
        status = 304
    lat = max(lat, 0.5)
    return Event(ts, "api-gateway", [_fmt_access(r, ts, method, pathf(r), status, lat)], rid, status >= 500)


def _billing(r, ts, minute):
    inc = _active("billing-svc", minute)
    roll = r.random()
    if inc == "INC-6" and roll < 0.22:
        return Event(ts, "billing-svc", [_fmt_json(ts, "billing-svc", "ERROR",
                     f"Charge declined by processor for invoice {r.integers(10000, 99999)} code "
                     f"{r.choice(['do_not_honor', 'processing_error'])}")], "bill_declined", True)
    if (inc == "INC-1" and roll < 0.45) or (not inc and roll < 0.008):
        if r.random() < 0.6:
            return Event(ts, "billing-svc", [_fmt_json(ts, "billing-svc", "ERROR",
                         f"Database query timeout after {r.integers(3000, 9000)}ms on table {r.choice(TABLES)}")],
                         "bill_db_timeout", True)
        return Event(ts, "billing-svc", [_fmt_json(ts, "billing-svc", "ERROR",
                     f"Connection pool exhausted active={r.integers(50, 64)} max=64")], "bill_pool", True)
    k = r.random()
    if k < 0.35:
        msg, tid, lvl = (f"Invoice {r.integers(10000, 99999)} created for account acct-{r.integers(1000, 9999)} "
                         f"amount {r.uniform(5, 900):.2f} EUR", "bill_invoice", "INFO")
    elif k < 0.65:
        msg, tid, lvl = f"Payment {_uuid(r)} captured in {r.integers(20, 400)}ms", "bill_payment", "INFO"
    elif k < 0.80:
        msg, tid, lvl = (f"Webhook delivered to partner {r.choice(PARTNERS)} status {r.choice([200, 202])}",
                         "bill_webhook", "INFO")
    elif k < 0.84:
        sub, plan = r.integers(1000, 9999), r.choice(["starter", "team", "enterprise"])
        if r.random() < 0.8:
            msg, tid, lvl = f"Subscription {sub} renewed for plan {plan}", "bill_sub_renewed", "INFO"
        else:
            msg, tid, lvl = f"Subscription {sub} cancelled for plan {plan}", "bill_sub_cancelled", "INFO"
    elif k < 0.93:
        msg, tid, lvl = (f"Retrying charge for invoice {r.integers(10000, 99999)} attempt {r.integers(1, 4)}",
                         "bill_retry", "WARN")
    else:
        msg, tid, lvl = f"Cache miss ratio {r.uniform(0.2, 0.5):.2f} above threshold", "bill_cache", "WARN"
    return Event(ts, "billing-svc", [_fmt_json(ts, "billing-svc", lvl, msg)], tid, False)


def _worker(r, ts, minute):
    inc = _active("worker", minute)
    roll = r.random()
    kind = None
    if inc == "INC-1" and roll < 0.5:
        kind = "db_connect"
    elif inc == "INC-2" and roll < 0.55:
        kind = "render_timeout"
    elif inc == "INC-3" and roll < 0.5:
        kind = "missing_key"
    elif not inc and roll < 0.015:
        kind = BACKGROUND_TB[int(r.integers(0, len(BACKGROUND_TB)))]
    if kind:
        lines = [_fmt_py(ts, "ERROR", f"Job {_uuid(r)} failed")] + _traceback(r, kind, r.random() < 0.3)
        return Event(ts, "worker", lines, "wk_failed", True, kind)
    k = r.random()
    if k < 0.4:
        msg, tid = f"Job {_uuid(r)} started queue={r.choice(QUEUES)}", "wk_started"
    elif k < 0.8:
        msg, tid = f"Job {_uuid(r)} finished in {r.uniform(0.1, 30):.2f}s", "wk_finished"
    else:
        msg, tid = f"Scheduled {r.integers(1, 200)} jobs for batch {r.integers(100, 9999)}", "wk_scheduled"
    return Event(ts, "worker", [_fmt_py(ts, "INFO", msg)], tid, False)


def _notify(r, ts, minute):
    inc = _active("notify-svc", minute)
    roll = r.random()
    if inc == "INC-3" and roll < 0.5:
        return Event(ts, "notify-svc", [_fmt_json(ts, "notify-svc", "ERROR",
                     f"Template render failed for template {r.choice(NOTIFY_TEMPLATES)}: "
                     f"missing variable {r.choice(MISSING_VARS)}")], "nt_render_fail", True)
    if (inc == "INC-5" and roll < 0.5) or (not inc and roll < 0.01):
        return Event(ts, "notify-svc", [_fmt_json(ts, "notify-svc", "ERROR",
                     f"Provider responded 429 for message {_uuid(r)} retry_after={r.integers(5, 60)}s")],
                     "nt_429", True)
    k = r.random()
    if k < 0.45:
        msg, tid = (f"Email queued for user {r.integers(1, 50000)} template {r.choice(NOTIFY_TEMPLATES)}",
                    "nt_email")
    elif k < 0.85:
        msg, tid = f"Push notification sent to device {_hex(r)} in {r.integers(5, 300)}ms", "nt_push"
    else:
        msg, tid = (f"Digest batch {r.integers(1, 999)} completed sent={r.integers(0, 5000)} "
                    f"skipped={r.integers(0, 50)}", "nt_digest")
    return Event(ts, "notify-svc", [_fmt_json(ts, "notify-svc", "INFO", msg)], tid, False)


def _blip(r, ts, svc):
    if svc == "worker":
        lines = [_fmt_py(ts, "ERROR", f"Job {_uuid(r)} failed")] + _traceback(r, "div_zero", False)
        return Event(ts, svc, lines, "wk_failed", True, "div_zero")
    if svc == "notify-svc":
        return Event(ts, svc, [_fmt_json(ts, svc, "ERROR", f"Provider responded 429 for message {_uuid(r)} "
                                         f"retry_after={r.integers(5, 60)}s")], "nt_429", True)
    return Event(ts, svc, [_fmt_json(ts, svc, "ERROR", f"Connection pool exhausted active=64 max=64")],
                 "bill_pool", True)


_w = np.array([x[3] for x in ROUTES], dtype=float)
_route_p = _w / _w.sum()

SERVICES = {  # service -> (events per minute, factory)
    "api-gateway": (40, _gateway),
    "billing-svc": (12, _billing),
    "worker": (10, _worker),
    "notify-svc": (8, _notify),
}


def generate_events(seed: int = 7, minutes: int = DURATION_MIN, start: datetime = START) -> list:
    """Return a time-sorted list of :class:`Event` objects."""
    r = np.random.default_rng(seed)
    events = []
    for m in range(minutes):
        diurnal = 1.0 + 0.25 * np.sin(2 * np.pi * m / minutes)
        surge = 3.0 if SURGE[0] <= m < SURGE[1] else 1.0
        for svc, (rate, fn) in SERVICES.items():
            mult = surge if svc in ("api-gateway", "billing-svc") else 1.0
            n = int(r.poisson(rate * diurnal * mult))
            secs = np.sort(r.uniform(0, 60, size=n))
            for s in secs:
                ts = start + timedelta(minutes=m, seconds=float(s))
                if svc == "api-gateway":  # access logs have second resolution
                    ts = ts.replace(microsecond=0)
                events.append(fn(r, ts, m))
            for bm, bsvc, bn in BLIPS:
                if bm == m and bsvc == svc:
                    for _ in range(bn):
                        events.append(_blip(r, start + timedelta(minutes=m, seconds=float(r.uniform(0, 60))), svc))
    events.sort(key=lambda e: e.ts)  # stable
    return events


def write_dataset(out_dir: str, seed: int = 7, minutes: int = DURATION_MIN) -> dict:
    """Generate and write ``app.log``, ``labels.csv`` and ``incidents.json``."""
    os.makedirs(out_dir, exist_ok=True)
    events = generate_events(seed, minutes)
    log_path = os.path.join(out_dir, "app.log")
    with open(log_path, "w", encoding="utf-8") as fh:
        for e in events:
            fh.write("\n".join(e.lines) + "\n")
    with open(os.path.join(out_dir, "labels.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["record", "service", "template", "is_error", "tb_kind"])
        for i, e in enumerate(events):
            w.writerow([i, e.service, e.template, int(e.is_error), e.tb_kind])
    incidents = {"start": START.isoformat(), "minutes": minutes, "seed": seed,
                 "incidents": [i.to_json(START) for i in INCIDENTS if
                               min(a for a, _ in i.windows.values()) < minutes],
                 "benign_surge": {"start": (START + timedelta(minutes=SURGE[0])).isoformat(),
                                  "end": (START + timedelta(minutes=SURGE[1])).isoformat()}}
    with open(os.path.join(out_dir, "incidents.json"), "w", encoding="utf-8") as fh:
        json.dump(incidents, fh, indent=2)
    return {"records": len(events), "lines": sum(len(e.lines) for e in events),
            "bytes": os.path.getsize(log_path), "path": log_path}
