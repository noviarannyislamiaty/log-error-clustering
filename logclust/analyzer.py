"""End-to-end streaming analysis: one pass over the log, bounded aggregates."""
from __future__ import annotations

import gzip
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Iterable, Optional

import pandas as pd

from .drain import Drain, mask
from .errors import ErrorClusterer
from .metrics import LatencyHistogram, MinuteCounter, minute_of
from .parser import ParseStats, iter_records
from .spikes import SpikeConfig, correlate, detect_spikes


@dataclass
class AnalysisConfig:
    drain_depth: int = 4
    drain_sim: float = 0.6
    traceback_frames: int = 2
    spike: SpikeConfig = field(default_factory=SpikeConfig)
    correlate_gap: int = 2
    keep_assignments: bool = True  # per-record template ids, needed for evaluation


@dataclass
class AnalysisResult:
    stats: ParseStats
    drain: Drain
    errors: ErrorClusterer
    timeseries: pd.DataFrame
    scored: pd.DataFrame
    alerts: list
    incidents: list
    latency_overall: LatencyHistogram
    latency_by_route: dict
    latency_by_minute: dict
    assignments: list
    error_assignments: list  # (record index, signature id)
    config: AnalysisConfig
    error_templates: dict = field(default_factory=dict)  # (cluster_id, service, minute) -> count

    def latency_table(self, top: int = 10) -> pd.DataFrame:
        rows = []
        for route, h in sorted(self.latency_by_route.items(), key=lambda kv: -kv[1].count)[:top]:
            rows.append({"route": route, "requests": h.count, "p50_ms": round(h.quantile(0.5), 1),
                         "p95_ms": round(h.quantile(0.95), 1), "p99_ms": round(h.quantile(0.99), 1)})
        return pd.DataFrame(rows)

    def p95_series(self) -> pd.DataFrame:
        rows = [{"minute": m, "p95_ms": h.quantile(0.95), "p50_ms": h.quantile(0.5), "requests": h.count}
                for m, h in sorted(self.latency_by_minute.items())]
        return pd.DataFrame(rows)

    def summary(self) -> dict:
        o = self.latency_overall
        return {
            "lines": self.stats.lines, "records": self.stats.records,
            "continuation_lines": self.stats.continuation_lines, "orphan_lines": self.stats.orphan_lines,
            "by_format": dict(self.stats.by_format),
            "templates": len(self.drain.clusters), "error_clusters": len(self.errors.clusters),
            "alerts": [a.to_dict() for a in self.alerts],
            "incidents": [i.to_dict() for i in self.incidents],
            "latency_overall_ms": {"p50": round(o.quantile(0.5), 1), "p95": round(o.quantile(0.95), 1),
                                   "p99": round(o.quantile(0.99), 1), "requests": o.count} if o.count else {},
            "top_templates": [{"id": c.cluster_id, "template": c.template, "count": c.size,
                               "services": c.services} for c in self.drain.templates()[:15]],
            "top_error_clusters": [c.to_dict() for c in self.errors.ranked()[:10]],
        }


def route_key(method: Optional[str], path: Optional[str]) -> str:
    p = (path or "").split("?", 1)[0]
    return f"{method or '?'} {mask(p)}"


def open_lines(path: str) -> Iterable[str]:
    """Open a (optionally gzipped) log file as a lazy line iterator."""
    if path.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


def analyze_lines(lines: Iterable[str], config: Optional[AnalysisConfig] = None) -> AnalysisResult:
    cfg = config or AnalysisConfig()
    stats = ParseStats()
    drain = Drain(depth=cfg.drain_depth, sim_threshold=cfg.drain_sim)
    errs = ErrorClusterer(k=cfg.traceback_frames)
    counter = MinuteCounter()
    lat_all = LatencyHistogram()
    lat_route: dict = defaultdict(LatencyHistogram)
    lat_minute: dict = defaultdict(LatencyHistogram)
    assignments, err_assign = [], []
    err_tpl: dict = defaultdict(int)
    for i, rec in enumerate(iter_records(lines, stats)):
        cl = drain.add(rec.message, rec.service)
        if cfg.keep_assignments:
            assignments.append(cl.cluster_id)
        counter.add(rec.service, rec.ts, rec.is_error)
        if rec.is_error:
            err_tpl[(cl.cluster_id, rec.service, minute_of(rec.ts))] += 1
        if rec.latency_ms is not None:
            lat_all.add(rec.latency_ms)
            lat_route[route_key(rec.method, rec.path)].add(rec.latency_ms)
            lat_minute[minute_of(rec.ts)].add(rec.latency_ms)
        if rec.extra_lines:
            ec = errs.add(rec.traceback, rec.service, rec.ts)
            if ec is not None:
                err_assign.append((i, ec.sig_id))
    ts = counter.frame()
    alerts, scored = detect_spikes(ts, cfg.spike)
    incidents = correlate(alerts, cfg.correlate_gap)
    return AnalysisResult(stats, drain, errs, ts, scored, alerts, incidents, lat_all, dict(lat_route),
                          dict(lat_minute), assignments, err_assign, cfg, dict(err_tpl))


def analyze_file(path: str, config: Optional[AnalysisConfig] = None) -> AnalysisResult:
    fh = open_lines(path)
    try:
        return analyze_lines(fh, config)
    finally:
        fh.close()


def incident_context(result: AnalysisResult, incident, top: int = 3) -> dict:
    """Facts about one correlated incident used by reports and summarizers."""
    start, end = incident.start, incident.end
    errs = [{"exc_type": c.exc_type, "top_frame": c.top_frame, "count": n,
             "example": max(c.messages.items(), key=lambda kv: kv[1])[0] if c.messages else ""}
            for c, n in result.errors.in_window(start, end, top + 5)
            if set(c.services) & set(incident.services)][:top]
    tpl_counts: dict = defaultdict(int)
    for (cid, svc, m), n in result.error_templates.items():
        if start <= m < end and svc in incident.services:
            tpl_counts[(cid, svc)] += n
    top_tpl = [{"template": result.drain.clusters[cid].template, "service": svc, "count": n}
               for (cid, svc), n in sorted(tpl_counts.items(), key=lambda kv: -kv[1])[:top + 2]]
    sc = result.scored
    win = sc[(sc["minute"] >= pd.Timestamp(start)) & (sc["minute"] < pd.Timestamp(end))]
    err_by_svc = win.groupby("service")["errors"].sum().to_dict() if not win.empty else {}
    lat = result.latency_by_minute
    in_win = [h for m, h in lat.items() if start <= m < end]
    before = [h for m, h in lat.items() if start - timedelta(minutes=30) <= m < start]
    def p95(hs):
        if not hs:
            return None
        acc = LatencyHistogram()
        for h in hs:
            acc.merge(h)
        return round(acc.quantile(0.95), 1)
    return {
        "id": incident.id, "start": start.isoformat(), "end": end.isoformat(),
        "duration_min": int((end - start).total_seconds() // 60),
        "services": incident.services, "first_service": incident.first_service,
        "alerts": [a.to_dict() for a in incident.alerts],
        "errors_by_service": {k: int(v) for k, v in err_by_svc.items() if v > 0 and k in incident.services},
        "top_tracebacks": errs,
        "top_error_templates": top_tpl,
        "gateway_p95_ms_during": p95(in_win), "gateway_p95_ms_before": p95(before),
    }
