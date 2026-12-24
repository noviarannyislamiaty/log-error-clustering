"""Streaming aggregates: per-minute error counts and log-bucketed latency histograms."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np
import pandas as pd


class LatencyHistogram:
    """Memory-bounded quantile sketch with relative error ~``alpha``.

    Values fall in geometric buckets ``(1+alpha)^i``; a quantile is answered
    with the bucket's geometric midpoint, so relative error <= alpha/2 for
    values above ``min_value``.
    """

    def __init__(self, alpha: float = 0.01, min_value: float = 0.01):
        if alpha <= 0:
            raise ValueError("alpha must be > 0")
        self.alpha = alpha
        self.min_value = min_value
        self._log_base = math.log1p(alpha)
        self.buckets: dict = defaultdict(int)
        self.count = 0
        self.total = 0.0
        self.max = 0.0

    def add(self, value: float) -> None:
        v = max(float(value), self.min_value)
        self.buckets[int(math.floor(math.log(v) / self._log_base))] += 1
        self.count += 1
        self.total += float(value)
        self.max = max(self.max, float(value))

    def merge(self, other: "LatencyHistogram") -> "LatencyHistogram":
        if other.alpha != self.alpha:
            raise ValueError("cannot merge histograms with different alpha")
        for k, v in other.buckets.items():
            self.buckets[k] += v
        self.count += other.count
        self.total += other.total
        self.max = max(self.max, other.max)
        return self

    def quantile(self, q: float) -> float:
        if not 0 <= q <= 1:
            raise ValueError("q must be in [0, 1]")
        if self.count == 0:
            return float("nan")
        rank = q * (self.count - 1)
        seen = 0
        for k in sorted(self.buckets):
            seen += self.buckets[k]
            if seen > rank:
                lo = math.exp(k * self._log_base)
                return lo * math.sqrt(1 + self.alpha)
        return self.max  # pragma: no cover

    @property
    def mean(self) -> float:
        return self.total / self.count if self.count else float("nan")


def minute_of(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


class MinuteCounter:
    """Per (service, minute) totals and error counts."""

    def __init__(self):
        self.total: dict = defaultdict(int)
        self.errors: dict = defaultdict(int)
        self.services: set = set()

    def add(self, service: str, ts: datetime, is_error: bool) -> None:
        key = (service, minute_of(ts))
        self.services.add(service)
        self.total[key] += 1
        if is_error:
            self.errors[key] += 1

    def frame(self) -> pd.DataFrame:
        """Dense frame: one row per service per minute (missing minutes -> 0)."""
        cols = ["service", "minute", "total", "errors", "rate"]
        if not self.total:
            return pd.DataFrame(columns=cols)
        minutes = [m for _, m in self.total]
        lo, hi = min(minutes), max(minutes)
        n = int((hi - lo).total_seconds() // 60) + 1
        grid = [lo + timedelta(minutes=i) for i in range(n)]
        rows = []
        for svc in sorted(self.services):
            for m in grid:
                t = self.total.get((svc, m), 0)
                e = self.errors.get((svc, m), 0)
                rows.append((svc, m, t, e, e / t if t else 0.0))
        return pd.DataFrame(rows, columns=cols)


def percentiles(values, qs=(50, 95, 99)) -> dict:
    arr = np.asarray(list(values), dtype=float)
    if arr.size == 0:
        return {f"p{q}": float("nan") for q in qs}
    return {f"p{q}": float(np.percentile(arr, q)) for q in qs}
