# logclust - log template mining, traceback clustering and incident detection

A streaming log analytics tool for a multi-service application. It reads mixed-format logs (JSON lines,
nginx-style access logs, Python tracebacks that span many lines) and produces:

- structured records from all three formats, with multi-line tracebacks folded into one record
- log templates mined with a **Drain-style algorithm written from scratch** (UUID / IP / hex / number masking)
- **traceback clusters** keyed by a normalised signature (exception type plus innermost frames, line numbers dropped)
- **error-rate spike detection** per service (rolling median + MAD robust z-score, or EWMA)
- **latency p50 / p95 / p99** per route from access logs (bounded-memory log-bucket histogram)
- an **incident timeline** that correlates spikes across services and names the service that alerted first
- a Markdown incident report, a PNG timeline chart, CSV/JSON exports, a CLI and a FastAPI service
- incident summaries from a deterministic offline summarizer, with an optional LLM adapter

![timeline](docs/timeline.png)

## Client problem (fictional)

*Brightlane Cloud* is a fictional B2B invoicing SaaS company with four services: an API gateway, a
billing service, a background worker and a notification service. Each service logs in its own format. When
something breaks, the on-call engineer greps through thousands of lines in three formats, cannot tell
whether a traceback is new or the same one again, and has to work out by hand which service failed first.
They asked for one tool that turns raw logs into "what broke, where, since when, and what it looks like".

All company names, services and log data in this repository are synthetic.

## Solution

```
                 +-------------------+
 app.log(.gz) -> | parser (streaming)|-- LogRecord(ts, service, level, message, status, latency, traceback)
                 +---------+---------+
                           |  one pass, bounded state
        +------------------+------------------+--------------------+-------------------+
        v                  v                  v                    v                   v
  Drain template     traceback signature   per-minute counters   latency histograms   error-template
  miner (masking)    clusterer             (service x minute)    (route, minute)      minute counts
        |                  |                  |                    |                   |
        |                  |                  v                    |                   |
        |                  |        spike detector (robust z / EWMA)                   |
        |                  |                  v                    |                   |
        |                  |        cross-service correlation -> incidents             |
        +--------+---------+------------------+--------------------+-------------------+
                 v
   incident context -> summarizer (offline | LLM adapter) -> Markdown report + PNG timeline + CSV/JSON
```

| Module | What it does |
|---|---|
| `logclust/generator.py` | Seeded synthetic logs: 4 services, 3 formats, 6 planted incidents, 4 noise blips, a benign traffic surge; writes ground truth |
| `logclust/parser.py` | Streaming parser; any line that does not start a record is attached to the previous record, so tracebacks (including chained ones) stay together |
| `logclust/drain.py` | Fixed-depth prefix tree keyed by token count and leading tokens, positional similarity, wildcard merge |
| `logclust/errors.py` | Signature = `ExceptionType|file:func>file:func` over the innermost *k* frames |
| `logclust/metrics.py` | Log-bucket latency histogram (about 1% relative error, mergeable) and dense per-minute counters |
| `logclust/spikes.py` | Robust z-score (rolling median/MAD with a binomial noise floor) and EWMA; flagged minutes merged into alerts, alerts correlated into incidents |
| `logclust/evaluation.py` | Grouping accuracy (Loghub definition), ARI/NMI, homogeneity/completeness, event-level precision/recall |
| `logclust/summarizer.py` | Deterministic offline summary; OpenAI-compatible `/chat/completions` adapter via `httpx` with fallback |
| `logclust/report.py` | Markdown report and matplotlib timeline |
| `logclust/cli.py`, `logclust/api.py` | CLI (`generate`, `analyze`, `templates`, `sweep`) and FastAPI app |

## How to run

```bash
python3 -m pip install -r requirements.txt

# 1. regenerate the synthetic dataset (identical to data/ for seed 7)
python3 -m logclust generate --out data --seed 7

# 2. analyze (file is streamed line by line; .gz also works) and score against ground truth
python3 -m logclust analyze data/app.log --out outputs \
    --labels data/labels.csv --incidents data/incidents.json

# 3. parameter sweeps used for the tables below
python3 -m logclust sweep data/app.log --labels data/labels.csv --incidents data/incidents.json

# 4. mine templates from any text log (stdin works too)
python3 -m logclust templates data/app.log --top 20

# 5. API
uvicorn logclust.api:app --port 8000
curl -s localhost:8000/health
curl -s -X POST localhost:8000/templates -H 'content-type: application/json' \
     -d '{"lines": ["Job 1 done", "Job 2 done"]}'
python3 scripts/demo_api.py          # saves outputs/api_analyze_example.json

# 6. tests
python3 -m pytest -q
```

Optional LLM summaries: set `LOGCLUST_LLM_API_KEY` (plus `LOGCLUST_LLM_BASE_URL`, `LOGCLUST_LLM_MODEL` for
any OpenAI-compatible endpoint) and pass `--summarizer llm`. Without a key it falls back to the offline text.

API endpoints: `GET /health`, `POST /analyze` (`{"text": ..., "method": "robust"|"ewma"}`),
`POST /templates`, `POST /tracebacks/signature`.

## Demo results (measured on the bundled dataset)

Dataset: 4 hours of synthetic logs, 19,491 lines, 17,761 records (10,380 access, 4,951 JSON, 2,430
Python logging), 1,730 traceback continuation lines, 2.4 MB. Ground truth: 26 templates, 5 traceback
root causes, 6 planted incidents covering 9 (service, window) events.

**Default settings** (`drain sim=0.6, depth=4`, traceback frames `k=2`, robust z >= 4, at least 3 errors per minute):

| Task | Metric | Result |
|---|---|---|
| Template mining | Grouping accuracy / ARI / NMI | **0.993** / 0.9999 / 0.9993 (25 templates found, 26 true) |
| Traceback clustering | Homogeneity / completeness | **1.0 / 1.0** (5 clusters, 5 root causes) |
| Spike detection | Event precision / recall / F1 | **0.833 / 1.0 / 0.909** (12 alerts, 2 false positives) |
| Spike detection | Mean delay from planted start | 0.44 min |
| Incident correlation | Incident precision / recall | 0.857 / 1.0 (7 detected, 6 planted) |
| Latency (all gateway requests) | p50 / p95 / p99 | 50.2 / 167.2 / 417.7 ms |
| Throughput | 19.5k lines | 0.68 s (about 28k lines/s, single core) |
| Throughput | 174k-line, 23 MB file (generated with `--minutes 2400`) | 6.35 s analysis, 218 MB peak RSS for the whole process |

The 7 per-route latency rows are in `outputs/latency_by_route.csv`; the full report is
`outputs/incident_report.md`.

What the errors are, honestly:

- **Template mining (0.993):** Drain merges `Subscription <n> renewed for plan <p>` and
  `Subscription <n> cancelled for plan <p>` because they differ in a single constant word. This is a known Drain
  limitation and was planted on purpose. A threshold of 0.7 separates them on this dataset (see the sweep),
  but the default stays at 0.6 because the threshold was not tuned on independent data.
- **False positives:** one 3-error blip on billing-svc (a planted noise blip) and a 3-error minute on the
  gateway that happened to sit next to INC-6, so DET-7 groups a gateway blip with the billing incident
  (exact service-set match 0.83).
- **Slow start on low-volume services:** notify-svc sends about 6-10 lines per minute, so INC-3 is only
  alerted three minutes after it starts, when a minute reaches the 3-error minimum.

### Sweeps (`outputs/sweep.csv`)

Drain similarity threshold:

| sim | 0.4 | 0.5 | 0.6 | 0.7 | 0.8 | 0.9 |
|---|---|---|---|---|---|---|
| grouping accuracy | 0.890 | 0.993 | 0.993 | 1.000 | 0.999 | 0.861 |
| templates found (26 true) | 24 | 25 | 25 | 26 | 29 | 52 |

Without masking, grouping accuracy was also 1.000 on this data: Drain's rule that tokens containing digits
route to a wildcard already covers these IDs. Masking is still on by default because it produces typed,
readable templates (`<UUID>`, `<IP>`, `<HEX>`) and keeps routing stable for IDs without digits.

Traceback signature depth (innermost frames):

| k | 0 (type only) | 1 | 2 | 3 | 4 |
|---|---|---|---|---|---|
| homogeneity | 0.935 | 1.0 | 1.0 | 1.0 | 1.0 |
| completeness | 1.0 | 1.0 | 1.0 | 0.854 | 0.720 |
| clusters (5 true) | 4 | 5 | 5 | 7 | 9 |

Type-only grouping merges two different `KeyError` root causes; deeper signatures start including an
optional retry-wrapper frame and split one cause into several clusters.

Spike detection, robust method (precision / recall):

| z threshold | min errors 2 | min errors 3 | min errors 4 |
|---|---|---|---|
| 3 | 0.43 / 1.0 | 0.83 / 1.0 | 1.0 / 1.0 |
| 4 | 0.56 / 1.0 | 0.83 / 1.0 | 1.0 / 1.0 |
| 6 | 0.75 / 1.0 | 0.91 / 1.0 | 1.0 / 1.0 |

On this dataset the minimum-errors gate matters more than the z threshold, because a background error rate
near zero makes almost any multi-error minute look extreme. Raising it to 4 removed all false positives here
but raised mean delay from 0.44 to 0.78 minutes. EWMA keeps recall at 1.0 up to
z = 5 (precision 0.83-0.91 at 3 minimum errors) and starts missing INC-3/notify-svc at z = 6. During development, the EWMA baseline at first learned from
early incident minutes that were under the error minimum, and missed that event. It now skips any minute
whose z-score is over the threshold, and a regression test covers this.

The benign 3x traffic surge (09:55-10:05) produced no alert, because detection uses error *rate*, not counts.

## Output files

| File | Content |
|---|---|
| `outputs/incident_report.md` | Overview, incident timeline with summaries, latency, templates, traceback clusters, evaluation |
| `outputs/timeline.png`, `docs/timeline.png` | Per-service error rate with detected alerts and planted incidents, plus gateway p95 |
| `outputs/summary.json`, `outputs/evaluation.json` | Machine-readable summary and scores |
| `outputs/alerts.csv`, `templates.csv`, `error_clusters.csv`, `timeseries.csv`, `latency_by_route.csv` | Exports |
| `outputs/sweep.csv` | All sweep rows |
| `outputs/api_analyze_example.json` | Example `/analyze` response |

## What is tested and what is not

167 pytest tests cover the parsers (all three formats, chained tracebacks, orphan lines, laziness), masking
and Drain behaviour (including the known merge failure), signatures, the histogram against numpy
percentiles, both detectors on controlled series (planted spike, quiet series, volume surge, merge gap, EWMA
contamination), every evaluation metric on hand-computed cases, the full pipeline against ground truth,
gzip input, report and chart generation, the CLI and every API endpoint.

Not tested:

- **No real LLM provider was called.** The adapter is tested only with `httpx.MockTransport` (request
  shape, success, HTTP errors, malformed JSON, network errors, fallback). Every summary in `outputs/` comes
  from the offline summarizer.
- All numbers come from synthetic data from one seed. The detector and Drain thresholds have not been
  validated on production logs. Real logs have more formats, clock skew and multi-line records that are not
  Python tracebacks.
- The live `uvicorn` server was smoke-tested by hand (`/health`, `/templates`). The automated tests use
  FastAPI's `TestClient`.
- The throughput numbers come from one run on the build machine and are not a benchmark suite.

## Limitations and next steps

- Drain needs a similarity threshold, and single-word differences can merge. A per-service threshold or a
  post-merge split on low-cardinality wildcard positions would help.
- Alerts use fixed one-minute buckets. Very low-volume services need longer buckets or a Poisson tail test.
- Correlation is time-proximity only. Adding service-dependency edges would cut coincidental groupings such
  as DET-7.
