import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from logclust.errors import ErrorClusterer, signature, signature_id
from logclust.metrics import LatencyHistogram, MinuteCounter, minute_of, percentiles
from logclust.parser import parse_traceback

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def tb(frames, exc="KeyError: 'x'", wrapper=False):
    lines = ["Traceback (most recent call last):"]
    if wrapper:
        lines += ['  File "app/retry.py", line 27, in with_retry', "    fn()"]
    for f, ln, fn in frames:
        lines += [f'  File "{f}", line {ln}, in {fn}', "    code()"]
    return "\n".join(lines + [exc])


A = [("app/pipeline.py", 88, "run"), ("app/transform.py", 203, "normalize_row")]


def test_signature_ignores_line_numbers():
    s1 = signature(parse_traceback(tb(A)))
    s2 = signature(parse_traceback(tb([("app/pipeline.py", 91, "run"), ("app/transform.py", 207, "normalize_row")])))
    assert s1 == s2 == "KeyError|pipeline.py:run>transform.py:normalize_row"


def test_signature_ignores_outer_wrapper_with_k2():
    assert signature(parse_traceback(tb(A, wrapper=True)), 2) == signature(parse_traceback(tb(A)), 2)


def test_signature_k3_includes_wrapper():
    assert signature(parse_traceback(tb(A, wrapper=True)), 3) != signature(parse_traceback(tb(A)), 3)


def test_signature_k0_is_type_only():
    assert signature(parse_traceback(tb(A)), 0) == "KeyError|"


def test_signature_distinguishes_same_type_different_location():
    other = [("app/main.py", 12, "bootstrap"), ("app/config.py", 33, "load")]
    assert signature(parse_traceback(tb(A))) != signature(parse_traceback(tb(other)))


def test_signature_id_stable_and_short():
    assert signature_id("abc") == signature_id("abc") and len(signature_id("abc")) == 10


def test_clusterer_counts_and_masks_messages():
    c = ErrorClusterer()
    for i in range(3):
        c.add(tb(A, exc=f"KeyError: 'row {i}'"), "worker", T0 + timedelta(seconds=30 * i))
    (cl,) = c.ranked()
    assert cl.count == 3 and cl.services == {"worker": 3}
    assert list(cl.messages) == ["'row <NUM>'"]
    assert cl.first_seen == T0 and cl.last_seen == T0 + timedelta(seconds=60)
    assert cl.top_frame == "transform.py:normalize_row"
    d = cl.to_dict()
    assert d["example_message"] == "'row <NUM>'" and d["count"] == 3


def test_clusterer_ignores_non_tracebacks():
    c = ErrorClusterer()
    assert c.add("plain text", "svc") is None and c.add(None) is None
    assert not c.clusters


def test_in_window_ranking():
    c = ErrorClusterer()
    other = [("app/metrics.py", 9, "ratio")]
    for i in range(4):
        c.add(tb(A), "w", T0 + timedelta(minutes=1))
    c.add(tb(other, "ZeroDivisionError: division by zero"), "w", T0 + timedelta(minutes=1))
    c.add(tb(other, "ZeroDivisionError: division by zero"), "w", T0 + timedelta(minutes=10))
    top = c.in_window(T0, T0 + timedelta(minutes=5))
    assert [n for _, n in top] == [4, 1]
    assert c.in_window(T0 + timedelta(hours=1), T0 + timedelta(hours=2)) == []


def test_histogram_accuracy_vs_numpy():
    rng = np.random.default_rng(1)
    x = rng.lognormal(np.log(80), 0.6, 20000)
    h = LatencyHistogram(alpha=0.01)
    for v in x:
        h.add(v)
    for q in (0.5, 0.95, 0.99):
        exact = np.quantile(x, q)
        assert abs(h.quantile(q) - exact) / exact < 0.02


def test_histogram_empty_and_bounds():
    h = LatencyHistogram()
    assert math.isnan(h.quantile(0.5)) and math.isnan(h.mean)
    with pytest.raises(ValueError):
        h.quantile(1.5)
    with pytest.raises(ValueError):
        LatencyHistogram(alpha=0)


def test_histogram_merge_and_mean():
    a, b = LatencyHistogram(), LatencyHistogram()
    for v in (10, 20):
        a.add(v)
    b.add(30)
    a.merge(b)
    assert a.count == 3 and a.mean == pytest.approx(20) and a.max == 30
    with pytest.raises(ValueError):
        a.merge(LatencyHistogram(alpha=0.05))


def test_histogram_memory_bounded():
    h = LatencyHistogram(alpha=0.01)
    for v in np.linspace(1, 1000, 100000):
        h.add(v)
    assert len(h.buckets) < 800


def test_histogram_handles_zero():
    h = LatencyHistogram()
    h.add(0.0)
    assert h.quantile(0.5) > 0


def test_minute_of():
    assert minute_of(T0 + timedelta(seconds=59, microseconds=5)) == T0


def test_minute_counter_dense_frame():
    mc = MinuteCounter()
    mc.add("a", T0, True)
    mc.add("a", T0 + timedelta(seconds=5), False)
    mc.add("b", T0 + timedelta(minutes=2), False)
    df = mc.frame()
    assert len(df) == 6  # 2 services x 3 minutes
    row = df[(df.service == "a") & (df.minute == T0)].iloc[0]
    assert row.total == 2 and row.errors == 1 and row.rate == 0.5
    assert df[(df.service == "a")]["total"].tolist() == [2, 0, 0]


def test_minute_counter_empty():
    assert MinuteCounter().frame().empty


def test_percentiles_helper():
    p = percentiles(range(1, 101))
    assert p["p50"] == pytest.approx(50.5) and p["p99"] == pytest.approx(99.01)
    assert math.isnan(percentiles([])["p95"])
