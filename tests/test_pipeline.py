import gzip
import json
import os
import shutil

import httpx
import pytest

from logclust.analyzer import AnalysisConfig, analyze_file, analyze_lines, incident_context, route_key
from logclust.evaluation import evaluate_result
from logclust.generator import INCIDENTS, generate_events, write_dataset
from logclust.parser import iter_records
from logclust.spikes import SpikeConfig


def test_generator_is_deterministic():
    a = generate_events(seed=11, minutes=20)
    b = generate_events(seed=11, minutes=20)
    assert [e.lines for e in a] == [e.lines for e in b]
    assert [e.lines for e in generate_events(seed=12, minutes=20)] != [e.lines for e in a]


def test_generator_sorted_and_mixed_formats():
    ev = generate_events(seed=1, minutes=15)
    assert all(x.ts <= y.ts for x, y in zip(ev, ev[1:]))
    firsts = {e.lines[0][0] for e in ev}
    assert "{" in firsts and any(c.isdigit() for c in firsts)


def test_dataset_files_and_size(dataset):
    for f in ("app.log", "labels.csv", "incidents.json"):
        assert os.path.exists(os.path.join(dataset["dir"], f))
    assert dataset["info"]["bytes"] < 5 * 1024 * 1024
    assert len(dataset["labels"]) == dataset["info"]["records"]
    assert len(dataset["incidents"]["incidents"]) == len(INCIDENTS)


def test_shipped_data_matches_generator(dataset):
    shipped = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "app.log")
    with open(shipped, "rb") as a, open(dataset["log"], "rb") as b:
        assert a.read() == b.read()


def test_tracebacks_present_with_chained_variant(dataset):
    text = open(dataset["log"], encoding="utf-8").read()
    assert "Traceback (most recent call last):" in text
    assert "The above exception was the direct cause" in text


def test_parser_record_count_matches_labels(dataset):
    with open(dataset["log"], encoding="utf-8") as fh:
        recs = list(iter_records(fh))
    assert len(recs) == len(dataset["labels"])
    services = [r.service for r in recs]
    assert services == [row["service"] for row in dataset["labels"]]


def test_parser_error_flags_match_labels(dataset):
    with open(dataset["log"], encoding="utf-8") as fh:
        flags = [int(r.is_error) for r in iter_records(fh)]
    assert flags == [int(row["is_error"]) for row in dataset["labels"]]


def test_analysis_basic_shape(result, dataset):
    assert result.stats.records == dataset["info"]["records"]
    assert result.stats.orphan_lines == 0
    assert set(result.timeseries.service) == {"api-gateway", "billing-svc", "worker", "notify-svc"}
    assert len(result.assignments) == result.stats.records


def test_template_mining_quality(result, dataset):
    ev = evaluate_result(result, dataset["labels"], dataset["incidents"])
    assert ev["templates"]["grouping_accuracy"] >= 0.95
    assert ev["templates"]["ari"] >= 0.95


def test_known_drain_merge_of_subscription_templates(result):
    tpls = [c.template for c in result.drain.clusters.values()]
    assert "Subscription <NUM> <*> for plan <*>" in tpls


def test_traceback_clusters_match_root_causes(result, dataset):
    ev = evaluate_result(result, dataset["labels"], dataset["incidents"])
    assert ev["traceback_clusters"]["homogeneity"] == 1.0
    assert ev["traceback_clusters"]["n_pred"] == ev["traceback_clusters"]["n_true"]


def test_type_only_signature_merges_keyerrors(dataset):
    r = analyze_file(dataset["log"], AnalysisConfig(traceback_frames=0, keep_assignments=False))
    ev = evaluate_result(r, dataset["labels"], dataset["incidents"])
    assert ev["traceback_clusters"]["homogeneity"] < 1.0


def test_spike_detection_recall(result, dataset):
    ev = evaluate_result(result, dataset["labels"], dataset["incidents"])
    assert ev["spikes"]["recall"] == 1.0
    assert ev["spikes"]["precision"] >= 0.75
    assert ev["incidents"]["incident_recall"] == 1.0


def test_no_alert_during_benign_surge(result, dataset):
    from logclust.parser import parse_iso
    s = parse_iso(dataset["incidents"]["benign_surge"]["start"])
    e = parse_iso(dataset["incidents"]["benign_surge"]["end"])
    assert not [a for a in result.alerts if a.start < e and a.end > s]


def test_db_outage_correlated_across_three_services(result):
    first = result.incidents[0]
    assert set(first.services) == {"billing-svc", "worker", "api-gateway"}
    assert first.first_service == "billing-svc"


def test_incident_context_facts(result):
    ctx = incident_context(result, result.incidents[0])
    assert ctx["top_tracebacks"][0]["exc_type"] == "ConnectionError"
    assert ctx["gateway_p95_ms_during"] > 2 * ctx["gateway_p95_ms_before"]
    assert all(v > 0 for v in ctx["errors_by_service"].values())
    assert all(t["service"] in ctx["services"] for t in ctx["top_error_templates"])


def test_latency_table(result):
    lt = result.latency_table()
    assert {"route", "requests", "p50_ms", "p95_ms", "p99_ms"} <= set(lt.columns)
    assert (lt["p50_ms"] <= lt["p95_ms"]).all() and (lt["p95_ms"] <= lt["p99_ms"]).all()
    assert "GET /api/v1/orders/<NUM>" in set(lt["route"])


def test_latency_vs_exact_percentiles(dataset, result):
    import numpy as np
    with open(dataset["log"], encoding="utf-8") as fh:
        lat = [r.latency_ms for r in iter_records(fh) if r.latency_ms is not None]
    for q in (0.5, 0.95, 0.99):
        exact = float(np.quantile(lat, q))
        assert abs(result.latency_overall.quantile(q) - exact) / exact < 0.02


def test_route_key_masks_ids():
    assert route_key("GET", "/api/v1/orders/123?x=1") == "GET /api/v1/orders/<NUM>"


def test_summary_json_serialisable(result):
    s = result.summary()
    json.dumps(s, default=str)
    assert s["templates"] == len(result.drain.clusters) and s["latency_overall_ms"]["requests"] > 0


def test_gzip_input_same_result(dataset, tmp_path):
    gz = tmp_path / "app.log.gz"
    with open(dataset["log"], "rb") as src, gzip.open(gz, "wb") as dst:
        shutil.copyfileobj(src, dst)
    r = analyze_file(str(gz), AnalysisConfig(keep_assignments=False))
    assert r.stats.records == dataset["info"]["records"]


def test_keep_assignments_off(dataset):
    lines = open(dataset["log"], encoding="utf-8").read().splitlines()[:2000]
    r = analyze_lines(lines, AnalysisConfig(keep_assignments=False))
    assert r.assignments == [] and r.stats.records > 0


def test_ewma_method_end_to_end(dataset):
    r = analyze_file(dataset["log"], AnalysisConfig(spike=SpikeConfig(method="ewma"), keep_assignments=False))
    ev = evaluate_result(r, dataset["labels"], dataset["incidents"])
    assert ev["spikes"]["recall"] >= 0.85


def test_empty_input():
    r = analyze_lines([])
    assert r.stats.records == 0 and r.alerts == [] and r.incidents == []
