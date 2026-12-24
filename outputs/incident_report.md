# Incident report - Brightlane Cloud (fictional) - synthetic logs

## Overview

- Lines read: 19,491; records: 17,761 (access 10,380, json 4,951, pylog 2,430); continuation lines folded into tracebacks: 1,730
- Log templates mined: 25; traceback clusters: 5
- Alerts: 12; correlated incidents: 7

![timeline](timeline.png)

## Incident timeline

### DET-1: 08:40-08:51 UTC (billing-svc, api-gateway, worker)

Between 08:40 and 08:51 UTC (11 min) error rates spiked on 3 services: billing-svc, api-gateway, worker. billing-svc alerted first, which makes it the most likely origin; the other services followed within the correlation window. Error volume: api-gateway 138, billing-svc 72, worker 55. Dominant traceback: ConnectionError at db.py:connect (55x), e.g. "could not connect to db-primary:<NUM> after <NUM> attempts". Top error message on api-gateway: "GET api v1 orders <NUM>" (83x). Gateway p95 latency rose from 141 ms to 774 ms.

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| billing-svc | 08:40 | 08:50 | 61.9% | 28.51 | 72 |
| api-gateway | 08:41 | 08:51 | 30.6% | 21.54 | 137 |
| worker | 08:41 | 08:50 | 83.3% | 29.01 | 55 |

### DET-2: 09:35-09:42 UTC (worker)

Between 09:35 and 09:42 UTC (7 min) error rates spiked on 1 service: worker. Error volume: worker 42. Dominant traceback: TimeoutError at http.py:post (42x), e.g. "upstream render-svc timed out after <NUM>s".

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| worker | 09:35 | 09:42 | 62.5% | 25.13 | 42 |

### DET-3: 10:20-10:32 UTC (worker, notify-svc)

Between 10:20 and 10:32 UTC (12 min) error rates spiked on 2 services: worker, notify-svc. worker alerted first, which makes it the most likely origin; the other services followed within the correlation window. Error volume: worker 48, notify-svc 27. Dominant traceback: KeyError at transform.py:normalize_row (48x), e.g. "'customer_id'". Top error message on notify-svc: "Template render failed for template <*> missing variable <*>" (27x).

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| worker | 10:20 | 10:32 | 70.0% | 22.25 | 48 |
| notify-svc | 10:24 | 10:25 | 42.9% | 11.4 | 3 |
| notify-svc | 10:27 | 10:31 | 62.5% | 17.77 | 13 |

### DET-4: 11:00-11:04 UTC (api-gateway)

Between 11:00 and 11:04 UTC (4 min) error rates spiked on 1 service: api-gateway. Error volume: api-gateway 33. Top error message on api-gateway: "GET api v1 catalog items page <NUM>" (10x).

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| api-gateway | 11:00 | 11:04 | 44.0% | 22.11 | 33 |

### DET-5: 11:16-11:17 UTC (billing-svc)

Between 11:16 and 11:17 UTC (1 min) error rates spiked on 1 service: billing-svc. Error volume: billing-svc 3. Top error message on billing-svc: "Connection pool exhausted active <NUM> max <NUM>" (3x).

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| billing-svc | 11:16 | 11:17 | 18.8% | 7.54 | 3 |

### DET-6: 11:25-11:32 UTC (notify-svc)

Between 11:25 and 11:32 UTC (7 min) error rates spiked on 1 service: notify-svc. Error volume: notify-svc 31. Top error message on notify-svc: "Provider responded <NUM> for message <UUID> retry_after <NUM>s" (31x).

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| notify-svc | 11:25 | 11:32 | 66.7% | 20.1 | 31 |

### DET-7: 11:44-11:50 UTC (api-gateway, billing-svc)

Between 11:44 and 11:50 UTC (6 min) error rates spiked on 2 services: api-gateway, billing-svc. api-gateway alerted first, which makes it the most likely origin; the other services followed within the correlation window. Error volume: billing-svc 15, api-gateway 4. Top error message on billing-svc: "Charge declined by processor for invoice <NUM> code <*>" (15x).

| service | start | end | peak error rate | peak z | errors |
|---|---|---|---|---|---|
| api-gateway | 11:44 | 11:45 | 8.3% | 5.03 | 3 |
| billing-svc | 11:46 | 11:50 | 50.0% | 15.89 | 14 |

## Latency (api-gateway access logs)

| route | requests | p50_ms | p95_ms | p99_ms |
|---|---|---|---|---|
| GET /api/v1/orders/<NUM> | 3160 | 45.9 | 131.7 | 401.4 |
| GET /api/v1/catalog/items | 2098 | 60.0 | 127.8 | 182.9 |
| GET /api/v1/users/<NUM>/profile | 1770 | 35.1 | 73.2 | 105.8 |
| POST /api/v1/orders | 1052 | 121.6 | 378.2 | 1033.1 |
| GET /health | 857 | 2.0 | 4.0 | 5.0 |
| PUT /api/v1/carts/<UUID> | 827 | 80.9 | 232.2 | 647.2 |
| DELETE /api/v1/carts/<UUID>/items/<NUM> | 616 | 49.2 | 103.7 | 142.6 |


## Top log templates (Drain)

| id | count | template | services |
|---|---|---|---|
| 4 | 3160 | `GET api v1 orders <NUM>` | api-gateway |
| 1 | 2098 | `GET api v1 catalog items page <NUM>` | api-gateway |
| 14 | 1770 | `GET api v1 users <NUM> profile` | api-gateway |
| 2 | 1052 | `POST api v1 orders` | api-gateway |
| 11 | 988 | `Invoice <NUM> created for account acct-<NUM> amount <NUM> EUR` | billing-svc |
| 9 | 935 | `Job <UUID> started queue <*>` | worker |
| 6 | 902 | `Job <UUID> finished in <NUM>s` | worker |
| 17 | 873 | `Payment <UUID> captured in <NUM>ms` | billing-svc |
| 3 | 857 | `GET health` | api-gateway |
| 8 | 827 | `PUT api v1 carts <UUID>` | api-gateway |
| 13 | 820 | `Email queued for user <NUM> template <*>` | notify-svc |
| 12 | 771 | `Push notification sent to device <HEX> in <NUM>ms` | notify-svc |


## Traceback clusters

| signature | count | example |
|---|---|---|
| `ConnectionError\|repo.py:fetch_batch>db.py:connect` | 62 | `could not connect to db-primary:<NUM> after <NUM> attempts` |
| `KeyError\|pipeline.py:run>transform.py:normalize_row` | 54 | `'customer_id'` |
| `TimeoutError\|render.py:export_pdf>http.py:post` | 42 | `upstream render-svc timed out after <NUM>s` |
| `ZeroDivisionError\|pipeline.py:run>metrics.py:ratio` | 8 | `division by zero` |
| `KeyError\|main.py:bootstrap>config.py:load` | 4 | `'FEATURE_FLAGS'` |


## Evaluation against ground truth

```json
{
  "templates": {
    "grouping_accuracy": 0.993,
    "ari": 0.9999,
    "nmi": 0.9993,
    "n_pred_templates": 25,
    "n_true_templates": 26
  },
  "traceback_clusters": {
    "homogeneity": 1.0,
    "completeness": 1.0,
    "v_measure": 1.0,
    "n_pred": 5,
    "n_true": 5
  },
  "spikes": {
    "alerts": 12,
    "truth_events": 9,
    "true_positive_alerts": 10,
    "false_positive_alerts": 2,
    "detected_events": 9,
    "precision": 0.8333,
    "recall": 1.0,
    "f1": 0.9091,
    "mean_delay_min": 0.44,
    "missed": [],
    "false_positives": [
      "billing-svc@2026-12-01T11:16:00+00:00",
      "api-gateway@2026-12-01T11:44:00+00:00"
    ]
  },
  "incidents": {
    "detected_incidents": 7,
    "truth_incidents": 6,
    "incident_recall": 1.0,
    "incident_precision": 0.8571,
    "exact_service_set_rate": 0.8333
  }
}
```

_Summaries generated by the `offline` summarizer._
