"""Command-line interface: ``python -m logclust {generate,analyze,templates,sweep}``."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import pandas as pd

from .analyzer import AnalysisConfig, analyze_file, analyze_lines
from .drain import Drain
from .evaluation import evaluate_result, load_incidents, load_labels
from .generator import DURATION_MIN, write_dataset
from .report import markdown_report, timeline_chart
from .spikes import SpikeConfig
from .summarizer import get_summarizer


def _config(args) -> AnalysisConfig:
    return AnalysisConfig(drain_depth=args.depth, drain_sim=args.sim, traceback_frames=args.frames,
                          spike=SpikeConfig(method=args.method, window=args.window,
                                            z_threshold=args.z, min_errors=args.min_errors),
                          keep_assignments=bool(args.labels))


def write_outputs(result, out_dir: str, summarizer_mode: str = "offline", labels=None, incidents=None) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    evaluation = evaluate_result(result, labels, incidents) if labels is not None and incidents else None
    pd.DataFrame([a.to_dict() for a in result.alerts]).to_csv(os.path.join(out_dir, "alerts.csv"), index=False)
    pd.DataFrame([{"id": c.cluster_id, "count": c.size, "template": c.template,
                   "services": json.dumps(c.services)} for c in result.drain.templates()]
                 ).to_csv(os.path.join(out_dir, "templates.csv"), index=False)
    pd.DataFrame([c.to_dict() for c in result.errors.ranked()]).to_csv(
        os.path.join(out_dir, "error_clusters.csv"), index=False)
    result.scored.to_csv(os.path.join(out_dir, "timeseries.csv"), index=False)
    result.latency_table(top=50).to_csv(os.path.join(out_dir, "latency_by_route.csv"), index=False)
    chart = timeline_chart(result, os.path.join(out_dir, "timeline.png"), incidents)
    summary = result.summary()
    if evaluation:
        summary["evaluation"] = evaluation
        with open(os.path.join(out_dir, "evaluation.json"), "w", encoding="utf-8") as fh:
            json.dump(evaluation, fh, indent=2)
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)
    md = markdown_report(result, get_summarizer(summarizer_mode), evaluation, os.path.basename(chart),
                         title="Incident report - Brightlane Cloud (fictional) - synthetic logs")
    with open(os.path.join(out_dir, "incident_report.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    return {"summary": summary, "evaluation": evaluation}


def cmd_generate(args) -> int:
    info = write_dataset(args.out, seed=args.seed, minutes=args.minutes)
    print(json.dumps(info, indent=2))
    return 0


def cmd_analyze(args) -> int:
    t0 = time.perf_counter()
    result = analyze_file(args.log, _config(args))
    elapsed = time.perf_counter() - t0
    labels = load_labels(args.labels) if args.labels else None
    incidents = load_incidents(args.incidents) if args.incidents else None
    out = write_outputs(result, args.out, args.summarizer, labels, incidents)
    print(f"records={result.stats.records} lines={result.stats.lines} templates={len(result.drain.clusters)} "
          f"error_clusters={len(result.errors.clusters)} alerts={len(result.alerts)} "
          f"incidents={len(result.incidents)} seconds={elapsed:.2f} "
          f"lines_per_sec={result.stats.lines / max(elapsed, 1e-9):,.0f}")
    if out["evaluation"]:
        ev = out["evaluation"]
        print(json.dumps({k: {kk: vv for kk, vv in v.items() if not isinstance(vv, list)}
                          for k, v in ev.items()}, indent=2))
    return 0


def cmd_templates(args) -> int:
    drain = Drain(depth=args.depth, sim_threshold=args.sim)
    src = open(args.log, encoding="utf-8", errors="replace") if args.log != "-" else sys.stdin
    try:
        for line in src:
            line = line.rstrip("\n")
            if line:
                drain.add(line)
    finally:
        if src is not sys.stdin:
            src.close()
    for c in drain.templates()[: args.top]:
        print(f"{c.size:8d}  {c.template}")
    return 0


def cmd_sweep(args) -> int:
    """Parameter sweeps used for the README ablation tables."""
    labels = load_labels(args.labels)
    incidents = load_incidents(args.incidents)
    rows = []
    with open(args.log, encoding="utf-8") as fh:
        lines = fh.readlines()
    for sim in (0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        r = analyze_lines(lines, AnalysisConfig(drain_sim=sim))
        ev = evaluate_result(r, labels, incidents)
        rows.append({"experiment": "drain_sim", "value": sim, **ev["templates"]})
    from .drain import Drain as _D
    from .parser import iter_records
    d = _D(use_masking=False)
    pred = [d.add(rec.message).cluster_id for rec in iter_records(lines)]
    from .evaluation import template_scores
    rows.append({"experiment": "no_masking", "value": 0.6,
                 **template_scores(pred, [x["template"] for x in labels])})
    for k in (0, 1, 2, 3, 4):
        r = analyze_lines(lines, AnalysisConfig(traceback_frames=k, keep_assignments=False))
        ev = evaluate_result(r, labels, incidents)
        rows.append({"experiment": "traceback_frames", "value": k, **ev["traceback_clusters"]})
    for method in ("robust", "ewma"):
        for z in (3.0, 4.0, 5.0, 6.0):
            for me in (2, 3, 4):
                r = analyze_lines(lines, AnalysisConfig(spike=SpikeConfig(method=method, z_threshold=z,
                                                                          min_errors=me),
                                                        keep_assignments=False))
                ev = evaluate_result(r, labels, incidents)
                sp = {k: v for k, v in ev["spikes"].items() if not isinstance(v, list)}
                rows.append({"experiment": f"spikes_{method}", "value": f"z={z},min_errors={me}", **sp,
                             **ev["incidents"]})
    df = pd.DataFrame(rows)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    df.to_csv(args.out, index=False)
    print(df.to_string(index=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="logclust", description="Streaming log analytics & incident detection")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write the seeded synthetic dataset")
    g.add_argument("--out", default="data")
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--minutes", type=int, default=DURATION_MIN)
    g.set_defaults(func=cmd_generate)

    def common(sp):
        sp.add_argument("--depth", type=int, default=4)
        sp.add_argument("--sim", type=float, default=0.6)

    a = sub.add_parser("analyze", help="analyze a log file (streamed) and write reports")
    a.add_argument("log")
    a.add_argument("--out", default="outputs")
    common(a)
    a.add_argument("--frames", type=int, default=2, help="innermost traceback frames in the signature")
    a.add_argument("--method", choices=["robust", "ewma"], default="robust")
    a.add_argument("--window", type=int, default=30)
    a.add_argument("--z", type=float, default=4.0)
    a.add_argument("--min-errors", type=int, default=3)
    a.add_argument("--summarizer", choices=["offline", "llm"], default="offline")
    a.add_argument("--labels", help="ground-truth labels.csv (enables evaluation)")
    a.add_argument("--incidents", help="ground-truth incidents.json")
    a.set_defaults(func=cmd_analyze)

    t = sub.add_parser("templates", help="mine templates from raw lines (file or - for stdin)")
    t.add_argument("log")
    common(t)
    t.add_argument("--top", type=int, default=30)
    t.set_defaults(func=cmd_templates)

    s = sub.add_parser("sweep", help="parameter sweeps against ground truth")
    s.add_argument("log")
    s.add_argument("--labels", required=True)
    s.add_argument("--incidents", required=True)
    s.add_argument("--out", default="outputs/sweep.csv")
    s.set_defaults(func=cmd_sweep)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
