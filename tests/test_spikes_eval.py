from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from logclust.evaluation import (cluster_scores, grouping_accuracy, incident_scores, spike_scores,
                                 template_scores, truth_events)
from logclust.spikes import Alert, SpikeConfig, correlate, detect_spikes, score_series

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def frame(errors_by_service, total=50):
    rows = []
    for svc, errs in errors_by_service.items():
        for i, e in enumerate(errs):
            rows.append((svc, pd.Timestamp(T0 + timedelta(minutes=i)), total, e, e / total))
    return pd.DataFrame(rows, columns=["service", "minute", "total", "errors", "rate"])


def base_errors(n=90, seed=0, p=0.01, total=50):
    return list(np.random.default_rng(seed).binomial(total, p, n))


@pytest.mark.parametrize("method", ["robust", "ewma"])
def test_detects_planted_spike(method):
    e = base_errors()
    for i in range(50, 56):
        e[i] = 20
    alerts, _ = detect_spikes(frame({"svc": e}), SpikeConfig(method=method))
    assert len(alerts) == 1
    a = alerts[0]
    assert a.start == T0 + timedelta(minutes=50) and a.minutes == 6 and a.errors == 120


@pytest.mark.parametrize("method", ["robust", "ewma"])
def test_quiet_series_has_no_alerts(method):
    alerts, _ = detect_spikes(frame({"svc": base_errors(seed=3)}), SpikeConfig(method=method))
    assert alerts == []


def test_min_errors_suppresses_tiny_blips():
    e = [0] * 60
    e[40] = 2
    alerts, _ = detect_spikes(frame({"svc": e}, total=10), SpikeConfig(min_errors=3))
    assert alerts == []
    alerts, _ = detect_spikes(frame({"svc": e}, total=10), SpikeConfig(min_errors=2))
    assert len(alerts) == 1


def test_volume_surge_without_rate_change_not_flagged():
    rows = []
    rng = np.random.default_rng(5)
    for i in range(90):
        total = 150 if 50 <= i < 60 else 50
        e = int(rng.binomial(total, 0.01))
        rows.append(("svc", pd.Timestamp(T0 + timedelta(minutes=i)), total, e, e / total))
    df = pd.DataFrame(rows, columns=["service", "minute", "total", "errors", "rate"])
    alerts, _ = detect_spikes(df)
    assert alerts == []


def test_warmup_period_never_flags():
    e = [25] + [0] * 30
    sc = score_series([50] * 31, e, SpikeConfig())
    assert not sc["flag"].iloc[:10].any()


def test_merge_gap_joins_close_flags():
    e = [i % 7 == 0 for i in range(90)]  # deterministic 0/1 background
    for i in (50, 51, 53, 54):
        e[i] = 20
    alerts, _ = detect_spikes(frame({"svc": e}), SpikeConfig(merge_gap=1))
    assert len(alerts) == 1 and alerts[0].minutes == 5
    alerts, _ = detect_spikes(frame({"svc": e}), SpikeConfig(merge_gap=0))
    assert len(alerts) == 2


def test_scored_frame_columns_and_unknown_method():
    _, sc = detect_spikes(frame({"a": base_errors(), "b": base_errors(seed=2)}))
    assert {"baseline", "scale", "z", "flag"} <= set(sc.columns) and set(sc.service) == {"a", "b"}
    with pytest.raises(ValueError):
        score_series([1, 2], [0, 0], SpikeConfig(method="magic"))


def test_empty_frame():
    alerts, _ = detect_spikes(pd.DataFrame(columns=["service", "minute", "total", "errors", "rate"]))
    assert alerts == []


def test_ewma_not_contaminated_by_gradual_incident():
    # incident starting with sub-min_errors minutes must still be detected later
    e = [0] * 60 + [2, 2, 2, 3, 3, 3, 3, 3] + [0] * 10
    alerts, _ = detect_spikes(frame({"svc": e}, total=5), SpikeConfig(method="ewma"))
    assert alerts and alerts[0].start >= T0 + timedelta(minutes=60)


def mk_alert(svc, a, b):
    return Alert(svc, T0 + timedelta(minutes=a), T0 + timedelta(minutes=b), 0.5, 10.0, 10, 0.0)


def test_correlate_groups_overlapping_and_near():
    inc = correlate([mk_alert("a", 10, 15), mk_alert("b", 16, 20), mk_alert("c", 40, 42)], gap_minutes=2)
    assert len(inc) == 2
    assert inc[0].services == ["a", "b"] and inc[0].first_service == "a"
    assert inc[0].end == T0 + timedelta(minutes=20) and inc[1].id == "DET-2"


def test_correlate_gap_zero_separates():
    assert len(correlate([mk_alert("a", 10, 15), mk_alert("b", 17, 20)], gap_minutes=0)) == 2


def test_alert_and_incident_to_dict():
    d = mk_alert("a", 0, 3).to_dict()
    assert d["minutes"] == 3 and d["service"] == "a"
    assert correlate([mk_alert("a", 0, 3)])[0].to_dict()["first_service"] == "a"


# ------------------------------------------------------------------ evaluation

def test_grouping_accuracy_perfect_and_relabelled():
    assert grouping_accuracy([1, 1, 2], ["a", "a", "b"]) == 1.0
    assert grouping_accuracy([7, 7, 3], ["a", "a", "b"]) == 1.0


def test_grouping_accuracy_over_merge():
    assert grouping_accuracy([1, 1, 1, 2], ["a", "a", "b", "c"]) == 0.25


def test_grouping_accuracy_over_split():
    assert grouping_accuracy([1, 2, 3], ["a", "a", "b"]) == pytest.approx(1 / 3)


def test_grouping_accuracy_errors():
    with pytest.raises(ValueError):
        grouping_accuracy([1], [])
    assert grouping_accuracy([], []) == 0.0


def test_template_scores_keys():
    s = template_scores([1, 1, 2], ["a", "a", "b"])
    assert s["ari"] == 1.0 and s["n_pred_templates"] == 2


def test_cluster_scores_homogeneity_vs_completeness():
    s = cluster_scores([1, 1, 2, 2], ["a", "a", "a", "a"])
    assert s["homogeneity"] == 1.0 and s["completeness"] < 1.0
    assert cluster_scores([], [])["v_measure"] == 0.0


INC = {"incidents": [
    {"id": "I1", "services": {"a": {"start": (T0 + timedelta(minutes=10)).isoformat(),
                                    "end": (T0 + timedelta(minutes=20)).isoformat()},
                              "b": {"start": (T0 + timedelta(minutes=11)).isoformat(),
                                    "end": (T0 + timedelta(minutes=20)).isoformat()}}},
    {"id": "I2", "services": {"a": {"start": (T0 + timedelta(minutes=60)).isoformat(),
                                    "end": (T0 + timedelta(minutes=65)).isoformat()}}}]}


def test_truth_events_flatten():
    assert len(truth_events(INC)) == 3


def test_spike_scores_precision_recall_delay():
    alerts = [mk_alert("a", 12, 20), mk_alert("b", 11, 19), mk_alert("a", 90, 91)]
    s = spike_scores(alerts, INC)
    assert s["recall"] == pytest.approx(2 / 3, abs=1e-3) and s["precision"] == pytest.approx(2 / 3, abs=1e-3)
    assert s["missed"] == ["I2/a"] and len(s["false_positives"]) == 1
    assert s["mean_delay_min"] == pytest.approx(1.0)


def test_spike_scores_wrong_service_not_matched():
    s = spike_scores([mk_alert("c", 10, 20)], INC)
    assert s["precision"] == 0.0 and s["recall"] == 0.0 and s["f1"] == 0.0


def test_spike_scores_tolerance():
    late = [mk_alert("a", 66, 67)]
    assert spike_scores(late, INC, tolerance_min=2)["detected_events"] == 1
    assert spike_scores(late, INC, tolerance_min=0)["detected_events"] == 0


def test_spike_scores_no_alerts():
    s = spike_scores([], INC)
    assert s["precision"] == 0.0 and s["mean_delay_min"] is None


def test_incident_scores():
    det = correlate([mk_alert("a", 10, 20), mk_alert("b", 11, 20), mk_alert("a", 100, 101)])
    s = incident_scores(det, INC)
    assert s["incident_recall"] == 0.5 and s["incident_precision"] == 0.5
    assert s["exact_service_set_rate"] == 1.0
