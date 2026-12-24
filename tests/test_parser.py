from datetime import datetime, timezone

import pytest

from logclust.parser import (ParseStats, iter_records, parse_access_line, parse_iso, parse_json_line,
                             parse_pylog_line, parse_record_start, parse_traceback)

ACCESS = ('10.1.2.3 - - [01/Dec/2026:08:00:05 +0000] "GET /api/v1/orders/42 HTTP/1.1" 502 120 "-" '
          '"acme-web/3.2" rt=0.250 svc=api-gateway')
JSONL = '{"ts": "2026-12-01T08:00:01.500Z", "service": "billing-svc", "level": "warning", "msg": "Retry 3"}'
PYLOG = "2026-12-01 08:00:02,123 ERROR [worker] Job abc failed"
TB = ["Traceback (most recent call last):",
      '  File "app/pipeline.py", line 88, in run',
      "    result = run(payload)",
      '  File "app/db.py", line 17, in connect',
      "    result = connect(payload)",
      "ConnectionError: could not connect to db-primary:5432"]


def test_parse_access_fields():
    r = parse_access_line(ACCESS)
    assert r.fmt == "access" and r.service == "api-gateway"
    assert r.status == 502 and r.method == "GET" and r.path == "/api/v1/orders/42"
    assert r.latency_ms == pytest.approx(250.0)
    assert r.ts == datetime(2026, 12, 1, 8, 0, 5, tzinfo=timezone.utc)


def test_access_error_level_from_status():
    assert parse_access_line(ACCESS).level == "ERROR"
    assert parse_access_line(ACCESS.replace(" 502 ", " 404 ")).level == "WARN"
    assert parse_access_line(ACCESS.replace(" 502 ", " 200 ")).level == "INFO"


def test_access_is_error_only_5xx():
    assert parse_access_line(ACCESS).is_error
    assert not parse_access_line(ACCESS.replace(" 502 ", " 404 ")).is_error


def test_access_without_extras_defaults_service():
    r = parse_access_line('10.0.0.1 - - [01/Dec/2026:08:00:05 +0000] "GET / HTTP/1.1" 200 12')
    assert r.service == "nginx" and r.latency_ms is None


def test_access_bad_timestamp_returns_none():
    assert parse_access_line(ACCESS.replace("01/Dec/2026", "99/Foo/2026")) is None


def test_parse_json_fields_and_level_alias():
    r = parse_json_line(JSONL)
    assert r.service == "billing-svc" and r.level == "WARN" and r.message == "Retry 3"
    assert r.ts.microsecond == 500000


@pytest.mark.parametrize("line", ["{not json", "[1,2]", '{"msg": "no ts"}', '{"ts": "garbage", "msg": "x"}'])
def test_parse_json_rejects_bad(line):
    assert parse_json_line(line) is None


def test_json_alternative_keys():
    r = parse_json_line('{"timestamp": "2026-12-01T08:00:00", "message": "hi"}')
    assert r.message == "hi" and r.service == "unknown" and r.ts.tzinfo is not None


def test_parse_pylog():
    r = parse_pylog_line(PYLOG)
    assert r.service == "worker" and r.level == "ERROR" and r.message == "Job abc failed"
    assert r.ts.microsecond == 123000


def test_parse_iso_comma_and_z():
    assert parse_iso("2026-12-01 08:00:02,5").microsecond == 500000
    assert parse_iso("2026-12-01T08:00:00Z").tzinfo == timezone.utc


@pytest.mark.parametrize("line", ["", "   File x", "Traceback (most recent call last):", "hello world",
                                  "ValueError: boom"])
def test_non_record_starts(line):
    assert parse_record_start(line) is None


def test_traceback_lines_fold_into_one_record():
    stats = ParseStats()
    recs = list(iter_records([PYLOG] + TB + [JSONL], stats))
    assert len(recs) == 2
    assert recs[0].traceback.splitlines()[0].startswith("Traceback")
    assert stats.continuation_lines == len(TB) and stats.records == 2


def test_trailing_blank_lines_trimmed():
    recs = list(iter_records([PYLOG] + TB + ["", ""]))
    assert recs[0].extra_lines[-1].startswith("ConnectionError")


def test_orphan_lines_counted():
    stats = ParseStats()
    recs = list(iter_records(["garbage before", ACCESS], stats))
    assert len(recs) == 1 and stats.orphan_lines == 1


def test_line_numbers_and_format_counts():
    stats = ParseStats()
    recs = list(iter_records([ACCESS, JSONL, PYLOG], stats))
    assert [r.line_no for r in recs] == [1, 2, 3]
    assert stats.by_format == {"access": 1, "json": 1, "pylog": 1}


def test_iter_records_is_lazy():
    def gen():
        yield ACCESS
        yield ACCESS
        raise RuntimeError("should not be consumed")
    it = iter_records(gen())
    assert next(it).fmt == "access"


def test_crlf_handled():
    recs = list(iter_records([ACCESS + "\r\n"]))
    assert recs[0].service == "api-gateway"


def test_to_dict_roundtrip_keys():
    d = parse_access_line(ACCESS).to_dict()
    assert {"ts", "service", "status", "latency_ms", "traceback"} <= set(d)


def test_parse_traceback_basic():
    tb = parse_traceback("\n".join(TB))
    assert tb.exc_type == "ConnectionError"
    assert tb.exc_message.startswith("could not connect")
    assert [f[2] for f in tb.frames] == ["run", "connect"] and tb.frames[1][1] == 17
    assert not tb.chained


def test_parse_traceback_chained_uses_last_block():
    text = "\n".join(TB[:3] + ["OSError: refused", "",
                               "The above exception was the direct cause of the following exception:", "",
                               "Traceback (most recent call last):", '  File "app/x.py", line 1, in outer',
                               "RuntimeError: wrapped"])
    tb = parse_traceback(text)
    assert tb.chained and tb.exc_type == "RuntimeError" and [f[2] for f in tb.frames] == ["outer"]


@pytest.mark.parametrize("text", [None, "", "just text", "Traceback (most recent call last):\n  File \"a\", line 1, in f"])
def test_parse_traceback_invalid(text):
    assert parse_traceback(text) is None


def test_exception_without_message():
    tb = parse_traceback("Traceback (most recent call last):\n  File \"a.py\", line 1, in f\nStopIteration")
    assert tb.exc_type == "StopIteration" and tb.exc_message == ""
