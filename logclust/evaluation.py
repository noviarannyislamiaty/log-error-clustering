"""Scoring against generator ground truth."""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sklearn.metrics import adjusted_rand_score, homogeneity_completeness_v_measure, normalized_mutual_info_score

from .parser import parse_iso


def load_labels(path: str) -> list:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def load_incidents(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def grouping_accuracy(pred: list, truth: list) -> float:
    """Loghub-style grouping accuracy: share of messages whose predicted group
    contains exactly the same messages as their ground-truth group."""
    if len(pred) != len(truth):
        raise ValueError("pred and truth must have equal length")
    if not pred:
        return 0.0
    truth_size = Counter(truth)
    pred_members = defaultdict(Counter)
    for p, t in zip(pred, truth):
        pred_members[p][t] += 1
    correct = 0
    for p, tc in pred_members.items():
        if len(tc) == 1:
            (t, n), = tc.items()
            if truth_size[t] == n:
                correct += n
    return correct / len(pred)


def template_scores(pred: list, truth: list) -> dict:
    return {"grouping_accuracy": round(grouping_accuracy(pred, truth), 4),
            "ari": round(float(adjusted_rand_score(truth, pred)), 4),
            "nmi": round(float(normalized_mutual_info_score(truth, pred)), 4),
            "n_pred_templates": len(set(pred)), "n_true_templates": len(set(truth))}


def cluster_scores(pred: list, truth: list) -> dict:
    if not pred:
        return {"homogeneity": 0.0, "completeness": 0.0, "v_measure": 0.0, "n_pred": 0, "n_true": 0}
    h, c, v = homogeneity_completeness_v_measure(truth, pred)
    return {"homogeneity": round(float(h), 4), "completeness": round(float(c), 4),
            "v_measure": round(float(v), 4), "n_pred": len(set(pred)), "n_true": len(set(truth))}


def truth_events(incidents: dict) -> list:
    """Flatten ground truth into (incident_id, service, start, end) events."""
    out = []
    for inc in incidents["incidents"]:
        for svc, w in inc["services"].items():
            out.append((inc["id"], svc, parse_iso(w["start"]), parse_iso(w["end"])))
    return out


def _overlaps(a_start, a_end, b_start, b_end, tol: timedelta) -> bool:
    return a_start < b_end + tol and b_start - tol < a_end


def spike_scores(alerts: list, incidents: dict, tolerance_min: int = 2) -> dict:
    """Event-level precision/recall of alerts against planted (service, window) events."""
    tol = timedelta(minutes=tolerance_min)
    events = truth_events(incidents)
    matched_alerts = set()
    detected, delays, missed = [], [], []
    for inc_id, svc, s, e in events:
        hits = [i for i, a in enumerate(alerts) if a.service == svc and _overlaps(a.start, a.end, s, e, tol)]
        if hits:
            detected.append((inc_id, svc))
            matched_alerts.update(hits)
            first = min(alerts[i].start for i in hits)
            delays.append(max(0.0, (first - s).total_seconds() / 60))
        else:
            missed.append(f"{inc_id}/{svc}")
    fps = [a for i, a in enumerate(alerts) if i not in matched_alerts]
    precision = len(matched_alerts) / len(alerts) if alerts else 0.0
    recall = len(detected) / len(events) if events else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"alerts": len(alerts), "truth_events": len(events), "true_positive_alerts": len(matched_alerts),
            "false_positive_alerts": len(fps), "detected_events": len(detected),
            "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
            "mean_delay_min": round(sum(delays) / len(delays), 2) if delays else None,
            "missed": missed,
            "false_positives": [f"{a.service}@{a.start.isoformat()}" for a in fps]}


def incident_scores(detected: list, incidents: dict, tolerance_min: int = 2) -> dict:
    """Incident-level recall/precision of correlated incidents vs planted incidents."""
    tol = timedelta(minutes=tolerance_min)
    truths = []
    for inc in incidents["incidents"]:
        starts = [parse_iso(w["start"]) for w in inc["services"].values()]
        ends = [parse_iso(w["end"]) for w in inc["services"].values()]
        truths.append((inc["id"], min(starts), max(ends), set(inc["services"])))
    hit_truth, hit_det, service_match = set(), set(), []
    for j, d in enumerate(detected):
        for inc_id, s, e, svcs in truths:
            if _overlaps(d.start, d.end, s, e, tol):
                hit_truth.add(inc_id)
                hit_det.add(j)
                service_match.append(set(d.services) == svcs)
    return {"detected_incidents": len(detected), "truth_incidents": len(truths),
            "incident_recall": round(len(hit_truth) / len(truths), 4) if truths else 0.0,
            "incident_precision": round(len(hit_det) / len(detected), 4) if detected else 0.0,
            "exact_service_set_rate": round(sum(service_match) / len(service_match), 4) if service_match else 0.0}


def evaluate_result(result, labels: list, incidents: dict) -> dict:
    """Score an AnalysisResult (templates, traceback clusters, spikes, incidents)."""
    out: dict = {}
    truth = [row["template"] for row in labels]
    if result.assignments and len(result.assignments) == len(truth):
        out["templates"] = template_scores(result.assignments, truth)
    kinds = {int(row["record"]): row["tb_kind"] for row in labels if row.get("tb_kind")}
    pairs = [(sid, kinds[i]) for i, sid in result.error_assignments if i in kinds]
    if pairs:
        out["traceback_clusters"] = cluster_scores([p for p, _ in pairs], [t for _, t in pairs])
    out["spikes"] = spike_scores(result.alerts, incidents)
    out["incidents"] = incident_scores(result.incidents, incidents)
    return out
