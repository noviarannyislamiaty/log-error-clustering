"""Error-rate spike detection per service and cross-service incident correlation."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd


@dataclass
class SpikeConfig:
    method: str = "robust"  # "robust" (rolling median + MAD) or "ewma"
    window: int = 30  # baseline minutes (robust)
    min_periods: int = 10
    z_threshold: float = 4.0
    min_errors: int = 3
    ewma_lambda: float = 0.1
    rate_floor: float = 0.01  # minimum baseline rate used for the binomial noise floor
    merge_gap: int = 1  # minutes; flagged minutes closer than this merge into one alert


@dataclass
class Alert:
    service: str
    start: datetime
    end: datetime  # exclusive
    peak_rate: float
    peak_z: float
    errors: int
    baseline_rate: float

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def to_dict(self) -> dict:
        return {"service": self.service, "start": self.start.isoformat(), "end": self.end.isoformat(),
                "minutes": self.minutes, "peak_rate": round(self.peak_rate, 4),
                "peak_z": round(self.peak_z, 2), "errors": self.errors,
                "baseline_rate": round(self.baseline_rate, 4)}


def _noise_floor(base: np.ndarray, n: np.ndarray, floor: float) -> np.ndarray:
    p = np.maximum(base, floor)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = np.sqrt(p * (1 - p) / np.maximum(n, 1))
    return s


def score_series(total, errors, cfg: SpikeConfig) -> pd.DataFrame:
    """Return per-minute baseline, scale, z-score and flag for one service."""
    total = np.asarray(total, dtype=float)
    errors = np.asarray(errors, dtype=float)
    rate = np.divide(errors, total, out=np.zeros_like(errors), where=total > 0)
    n = len(rate)
    base = np.full(n, np.nan)
    scale = np.full(n, np.nan)
    if cfg.method == "robust":
        s = pd.Series(rate)
        med = s.shift(1).rolling(cfg.window, min_periods=cfg.min_periods).median()
        mad = (s.shift(1) - med).abs().rolling(cfg.window, min_periods=cfg.min_periods).median()
        base = med.to_numpy()
        scale = np.maximum(1.4826 * mad.to_numpy(), _noise_floor(base, total, cfg.rate_floor))
        flags = np.zeros(n, dtype=bool)
    elif cfg.method == "ewma":
        lam = cfg.ewma_lambda
        mean, var, seen = 0.0, 0.0, 0
        flags = np.zeros(n, dtype=bool)
        for i in range(n):
            if seen >= cfg.min_periods:
                base[i] = mean
                scale[i] = max(math.sqrt(var), float(_noise_floor(np.array([mean]), np.array([total[i]]),
                                                               cfg.rate_floor)[0]))
            z_i = (rate[i] - base[i]) / scale[i] if seen >= cfg.min_periods else 0.0
            is_flag = seen >= cfg.min_periods and z_i >= cfg.z_threshold and errors[i] >= cfg.min_errors
            flags[i] = is_flag
            suspicious = seen >= cfg.min_periods and z_i >= cfg.z_threshold
            if total[i] > 0 and not suspicious:  # do not learn from anomalous minutes
                if seen == 0:
                    mean = rate[i]
                else:
                    diff = rate[i] - mean
                    mean += lam * diff
                    var = (1 - lam) * (var + lam * diff * diff)
                seen += 1
    else:
        raise ValueError(f"unknown method {cfg.method!r}")
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (rate - base) / scale
    z = np.where(np.isfinite(z), z, 0.0)
    if cfg.method == "robust":
        flags = (z >= cfg.z_threshold) & (errors >= cfg.min_errors)
    return pd.DataFrame({"rate": rate, "baseline": base, "scale": scale, "z": z, "flag": flags})


def detect_spikes(ts: pd.DataFrame, cfg: SpikeConfig | None = None) -> tuple:
    """Detect alerts in a dense per-minute frame (columns service, minute, total, errors).

    Returns ``(alerts, scored_frame)``.
    """
    cfg = cfg or SpikeConfig()
    alerts, parts = [], []
    if ts.empty:
        return alerts, ts.assign(baseline=[], scale=[], z=[], flag=[])
    for svc, g in ts.groupby("service", sort=True):
        g = g.sort_values("minute").reset_index(drop=True)
        sc = score_series(g["total"], g["errors"], cfg)
        g = pd.concat([g.drop(columns=["rate"], errors="ignore"), sc], axis=1)
        parts.append(g)
        alerts.extend(_merge_flags(svc, g, cfg))
    alerts.sort(key=lambda a: (a.start, a.service))
    return alerts, pd.concat(parts, ignore_index=True)


def _merge_flags(svc: str, g: pd.DataFrame, cfg: SpikeConfig) -> list:
    out = []
    idx = np.flatnonzero(g["flag"].to_numpy())
    if idx.size == 0:
        return out
    groups, cur = [], [idx[0]]
    for i in idx[1:]:
        if i - cur[-1] <= cfg.merge_gap + 1:
            cur.append(i)
        else:
            groups.append(cur)
            cur = [i]
    groups.append(cur)
    for grp in groups:
        sl = g.iloc[grp[0]: grp[-1] + 1]
        peak = sl["z"].idxmax()
        out.append(Alert(svc, pd.Timestamp(sl["minute"].iloc[0]).to_pydatetime(),
                         (pd.Timestamp(sl["minute"].iloc[-1]) + pd.Timedelta(minutes=1)).to_pydatetime(),
                         float(sl.loc[peak, "rate"]), float(sl.loc[peak, "z"]), int(sl["errors"].sum()),
                         float(sl["baseline"].iloc[0]) if not np.isnan(sl["baseline"].iloc[0]) else 0.0))
    return out


# ---------------------------------------------------------------- correlation


@dataclass
class CorrelatedIncident:
    id: str
    start: datetime
    end: datetime
    alerts: list = field(default_factory=list)

    @property
    def services(self) -> list:
        seen = []
        for a in sorted(self.alerts, key=lambda a: a.start):
            if a.service not in seen:
                seen.append(a.service)
        return seen

    @property
    def first_service(self) -> str:
        return self.services[0] if self.alerts else ""

    def to_dict(self) -> dict:
        return {"id": self.id, "start": self.start.isoformat(), "end": self.end.isoformat(),
                "services": self.services, "first_service": self.first_service,
                "alerts": [a.to_dict() for a in self.alerts]}


def correlate(alerts: list, gap_minutes: int = 2) -> list:
    """Merge alerts from any service whose windows overlap or sit within ``gap_minutes``."""
    out: list = []
    for a in sorted(alerts, key=lambda a: a.start):
        if out and a.start <= out[-1].end + timedelta(minutes=gap_minutes):
            inc = out[-1]
            inc.alerts.append(a)
            inc.end = max(inc.end, a.end)
        else:
            out.append(CorrelatedIncident(f"DET-{len(out) + 1}", a.start, a.end, [a]))
    return out
