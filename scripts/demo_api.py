"""Call the FastAPI app in-process and save an example /analyze response."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from logclust.api import app  # noqa: E402

client = TestClient(app)
with open(os.path.join(ROOT, "data", "app.log"), encoding="utf-8") as fh:
    text = fh.read()
resp = client.post("/analyze", json={"text": text})
body = resp.json()
example = {"status_code": resp.status_code, "records": body["records"], "templates": body["templates"],
           "error_clusters": body["error_clusters"], "latency_overall_ms": body["latency_overall_ms"],
           "incident_summaries": body["incident_summaries"], "alerts": body["alerts"][:3]}
out = os.path.join(ROOT, "outputs", "api_analyze_example.json")
with open(out, "w", encoding="utf-8") as fh:
    json.dump(example, fh, indent=2)
print(json.dumps(example["incident_summaries"][0], indent=2))
