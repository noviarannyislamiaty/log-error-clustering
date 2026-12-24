import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from logclust.api import app
from logclust.cli import build_parser, main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def cli_out(dataset, tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    rc = main(["analyze", dataset["log"], "--out", str(out), "--labels",
               os.path.join(dataset["dir"], "labels.csv"), "--incidents",
               os.path.join(dataset["dir"], "incidents.json")])
    assert rc == 0
    return out


def test_cli_generate(tmp_path, capsys):
    assert main(["generate", "--out", str(tmp_path), "--minutes", "5", "--seed", "3"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["records"] > 0 and (tmp_path / "app.log").exists()


@pytest.mark.parametrize("name", ["alerts.csv", "templates.csv", "error_clusters.csv", "timeseries.csv",
                                  "latency_by_route.csv", "timeline.png", "summary.json",
                                  "incident_report.md", "evaluation.json"])
def test_cli_analyze_outputs(cli_out, name):
    assert (cli_out / name).stat().st_size > 0


def test_cli_evaluation_json(cli_out):
    ev = json.loads((cli_out / "evaluation.json").read_text())
    assert {"templates", "traceback_clusters", "spikes", "incidents"} <= set(ev)


def test_cli_analyze_without_labels(dataset, tmp_path):
    assert main(["analyze", dataset["log"], "--out", str(tmp_path), "--method", "ewma"]) == 0
    assert not (tmp_path / "evaluation.json").exists()
    assert "Incident report" in (tmp_path / "incident_report.md").read_text()


def test_cli_templates_from_file(tmp_path, capsys):
    f = tmp_path / "x.log"
    f.write_text("User 1 logged in\nUser 2 logged in\nDisk full on /dev/sda1\n")
    assert main(["templates", str(f), "--top", "5"]) == 0
    out = capsys.readouterr().out
    assert "2  User <NUM> logged in" in out


def test_cli_parser_rejects_bad_method():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["analyze", "x.log", "--method", "nope"])


def test_module_entrypoint_runs(tmp_path):
    env = dict(os.environ, PYTHONPATH=ROOT)
    proc = subprocess.run([sys.executable, "-m", "logclust", "generate", "--out", str(tmp_path), "--minutes", "3"],
                          capture_output=True, text=True, env=env, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_api_analyze(client, dataset):
    text = open(dataset["log"], encoding="utf-8").read()
    r = client.post("/analyze", json={"text": text})
    assert r.status_code == 200
    body = r.json()
    assert body["records"] == dataset["info"]["records"]
    assert len(body["incident_summaries"]) == len(body["incidents"]) >= 5
    assert body["latency_by_route"]


def test_api_analyze_rejects_empty(client):
    assert client.post("/analyze", json={"text": "nothing parseable here"}).status_code == 422


def test_api_analyze_validates_method(client):
    assert client.post("/analyze", json={"text": "x", "method": "magic"}).status_code == 422


def test_api_templates(client):
    r = client.post("/templates", json={"lines": ["Job 1 done", "Job 2 done", "", "Disk 3 full now"]})
    body = r.json()
    assert body["assignments"][0] == body["assignments"][1]
    assert body["templates"][0]["template"] == "Job <NUM> done"


def test_api_traceback_signature(client):
    tb = ('Traceback (most recent call last):\n  File "app/a.py", line 3, in f\n'
          '  File "app/b.py", line 9, in g\nValueError: bad 42')
    body = client.post("/tracebacks/signature", json={"text": tb}).json()
    assert body["signature"] == "ValueError|a.py:f>b.py:g" and len(body["frames"]) == 2
    assert client.post("/tracebacks/signature", json={"text": "nope"}).status_code == 422
