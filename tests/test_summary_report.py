import json

import httpx
import pytest

from logclust.analyzer import incident_context
from logclust.report import markdown_report, timeline_chart
from logclust.summarizer import LLMSummarizer, OfflineSummarizer, get_summarizer

CTX = {"id": "DET-1", "start": "2026-12-01T08:40:00+00:00", "end": "2026-12-01T08:51:00+00:00",
       "duration_min": 11, "services": ["billing-svc", "worker"], "first_service": "billing-svc",
       "errors_by_service": {"billing-svc": 70, "worker": 50},
       "top_tracebacks": [{"exc_type": "ConnectionError", "top_frame": "db.py:connect", "count": 50,
                           "example": "could not connect"}],
       "top_error_templates": [{"template": "Connection pool exhausted active <NUM> max <NUM>",
                                "service": "billing-svc", "count": 30}],
       "gateway_p95_ms_before": 140.0, "gateway_p95_ms_during": 770.0}


def test_offline_summary_content():
    s = OfflineSummarizer().summarize(CTX)
    assert "08:40" in s and "billing-svc alerted first" in s
    assert "ConnectionError at db.py:connect" in s and "140 ms to 770 ms" in s


def test_offline_summary_deterministic():
    assert OfflineSummarizer().summarize(CTX) == OfflineSummarizer().summarize(dict(CTX))


def test_offline_summary_single_service_minimal():
    ctx = {"start": "2026-12-01T09:00:00", "end": "2026-12-01T09:05:00", "duration_min": 5,
           "services": ["worker"], "first_service": "worker"}
    s = OfflineSummarizer().summarize(ctx)
    assert "1 service: worker" in s and "alerted first" not in s


def test_get_summarizer():
    assert get_summarizer("offline").name == "offline"
    assert isinstance(get_summarizer("llm"), LLMSummarizer)
    with pytest.raises(ValueError):
        get_summarizer("x")


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_llm_without_key_falls_back(monkeypatch):
    monkeypatch.delenv("LOGCLUST_LLM_API_KEY", raising=False)
    s = LLMSummarizer(client=_client(lambda r: httpx.Response(500)))
    assert s.summarize(CTX) == OfflineSummarizer().summarize(CTX) and s.last_error == "no api key"


def test_llm_success_with_mock_transport():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": " DB outage summary. "}}]})

    s = LLMSummarizer(api_key="k", base_url="https://llm.example/v1/", model="m", client=_client(handler))
    assert s.summarize(CTX) == "DB outage summary."
    assert seen["url"] == "https://llm.example/v1/chat/completions" and seen["auth"] == "Bearer k"
    assert seen["body"]["model"] == "m" and seen["body"]["temperature"] == 0
    assert "ConnectionError" in seen["body"]["messages"][1]["content"]


@pytest.mark.parametrize("resp", [httpx.Response(500), httpx.Response(200, json={"choices": []}),
                                  httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
                                  httpx.Response(200, text="not json")])
def test_llm_errors_fall_back(resp):
    s = LLMSummarizer(api_key="k", client=_client(lambda r: resp))
    assert s.summarize(CTX) == OfflineSummarizer().summarize(CTX)
    assert s.last_error


def test_llm_network_error_falls_back():
    def handler(r):
        raise httpx.ConnectError("down")
    s = LLMSummarizer(api_key="k", client=_client(handler))
    assert s.summarize(CTX).startswith("Between")


def test_timeline_chart_png(result, dataset, tmp_path):
    p = timeline_chart(result, str(tmp_path / "t.png"), dataset["incidents"])
    with open(p, "rb") as fh:
        assert fh.read(8) == b"\x89PNG\r\n\x1a\n"


def test_timeline_chart_without_truth(result, tmp_path):
    from PIL import Image
    p = timeline_chart(result, str(tmp_path / "t.png"))
    w, h = Image.open(p).size
    assert w > 1000 and h > 500


def test_markdown_report_sections(result, dataset):
    md = markdown_report(result, OfflineSummarizer(), {"x": 1}, "timeline.png")
    for section in ("## Overview", "## Incident timeline", "## Latency", "## Top log templates",
                    "## Traceback clusters", "## Evaluation against ground truth", "![timeline](timeline.png)"):
        assert section in md
    assert md.count("### DET-") == len(result.incidents)


def test_markdown_report_no_incidents():
    from logclust.analyzer import analyze_lines
    r = analyze_lines(['{"ts": "2026-12-01T08:00:00Z", "service": "a", "level": "INFO", "msg": "ok"}'])
    md = markdown_report(r, OfflineSummarizer())
    assert "No error-rate spikes detected." in md


def test_incident_summaries_for_all(result):
    s = OfflineSummarizer()
    for inc in result.incidents:
        assert s.summarize(incident_context(result, inc)).startswith("Between")
