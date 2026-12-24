"""Markdown incident report and PNG timeline chart."""
from __future__ import annotations

import json
import os
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
import pandas as pd  # noqa: E402

from .analyzer import AnalysisResult, incident_context  # noqa: E402
from .evaluation import truth_events  # noqa: E402

INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
SERIES, ALERT, TRUTH = "#257de0", "#f47230", "#d9d9d9"


def timeline_chart(result: AnalysisResult, path: str, incidents: Optional[dict] = None) -> str:
    sc = result.scored
    services = sorted(sc["service"].unique()) if not sc.empty else []
    p95 = result.p95_series()
    rows = len(services) + (1 if not p95.empty else 0)
    fig, axes = plt.subplots(max(rows, 1), 1, figsize=(12, 1.7 * max(rows, 1) + 1.0), sharex=True)
    axes = list(axes) if rows > 1 else [axes]
    truth = truth_events(incidents) if incidents else []
    for ax, svc in zip(axes, services):
        g = sc[sc["service"] == svc]
        for _, tsvc, s, e in truth:
            if tsvc == svc:
                ax.axvspan(s, e, color=TRUTH, alpha=0.6, lw=0)
        for a in result.alerts:
            if a.service == svc:
                ax.axvspan(a.start, a.end, ymin=0.9, ymax=1.0, color=ALERT, lw=0)
        ax.plot(g["minute"], g["rate"] * 100, color=SERIES, lw=1.4)
        ax.set_ylabel("error %", color=INK2, fontsize=8)
        ax.set_title(svc, loc="left", fontsize=9, color=INK, pad=2)
        ax.set_ylim(0, max(5.0, float(g["rate"].max()) * 110))
    if not p95.empty:
        ax = axes[len(services)]
        ax.plot(p95["minute"], p95["p95_ms"], color=SERIES, lw=1.4)
        ax.set_ylabel("ms", color=INK2, fontsize=8)
        ax.set_title("api-gateway p95 latency", loc="left", fontsize=9, color=INK, pad=2)
    for ax in axes:
        ax.grid(axis="y", color=GRID, lw=0.6)
        ax.tick_params(colors=INK2, labelsize=8)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(AXIS)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    axes[-1].set_xlabel("time (UTC)", color=INK2, fontsize=8)
    handles = [Patch(color=SERIES, label="per-minute error rate / p95"), Patch(color=ALERT, label="detected alert")]
    if truth:
        handles.append(Patch(color=TRUTH, label="planted incident (ground truth)"))
    fig.legend(handles=handles, loc="upper right", bbox_to_anchor=(0.99, 0.995), ncol=3, frameon=False, fontsize=8, labelcolor=INK2)
    fig.suptitle("Error-rate spikes and incident timeline", x=0.01, ha="left", y=0.995, fontsize=11, color=INK)
    fig.tight_layout()
    fig.subplots_adjust(top=1 - 0.75 / fig.get_figheight())
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fig.savefig(path, dpi=130, facecolor="white")
    plt.close(fig)
    return path


def _md_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_none_\n"
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        out.append("| " + " | ".join(str(r[c]).replace("|", "\\|") for c in cols) + " |")
    return "\n".join(out) + "\n"


def markdown_report(result: AnalysisResult, summarizer, evaluation: Optional[dict] = None,
                    chart_name: Optional[str] = None, title: str = "Incident report") -> str:
    s = result.summary()
    lines = [f"# {title}", ""]
    lines += ["## Overview", "",
              f"- Lines read: {s['lines']:,}; records: {s['records']:,} "
              f"({', '.join(f'{k} {v:,}' for k, v in sorted(s['by_format'].items()))}); "
              f"continuation lines folded into tracebacks: {s['continuation_lines']:,}",
              f"- Log templates mined: {s['templates']}; traceback clusters: {s['error_clusters']}",
              f"- Alerts: {len(result.alerts)}; correlated incidents: {len(result.incidents)}", ""]
    if chart_name:
        lines += [f"![timeline]({chart_name})", ""]
    lines += ["## Incident timeline", ""]
    if not result.incidents:
        lines += ["No error-rate spikes detected.", ""]
    for inc in result.incidents:
        ctx = incident_context(result, inc)
        lines += [f"### {inc.id}: {ctx['start'][11:16]}-{ctx['end'][11:16]} UTC "
                  f"({', '.join(ctx['services'])})", "", summarizer.summarize(ctx), ""]
        al = pd.DataFrame([{"service": a["service"], "start": a["start"][11:16], "end": a["end"][11:16],
                            "peak error rate": f"{a['peak_rate']:.1%}", "peak z": a["peak_z"],
                            "errors": a["errors"]} for a in ctx["alerts"]])
        lines += [_md_table(al)]
    lines += ["## Latency (api-gateway access logs)", "", _md_table(result.latency_table()), ""]
    tpl = pd.DataFrame([{"id": c.cluster_id, "count": c.size, "template": f"`{c.template}`",
                         "services": ", ".join(c.services)} for c in result.drain.templates()[:12]])
    lines += ["## Top log templates (Drain)", "", _md_table(tpl), ""]
    ec = pd.DataFrame([{"signature": f"`{c.signature}`", "count": c.count,
                        "example": f"`{max(c.messages, key=c.messages.get)}`" if c.messages else ""}
                       for c in result.errors.ranked()[:10]])
    lines += ["## Traceback clusters", "", _md_table(ec), ""]
    if evaluation:
        lines += ["## Evaluation against ground truth", "", "```json",
                  json.dumps(evaluation, indent=2, default=str), "```", ""]
    lines += [f"_Summaries generated by the `{summarizer.name}` summarizer._", ""]
    return "\n".join(lines)
