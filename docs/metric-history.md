# Metric history

Charts of GPU utilisation, GPU memory, queue depth and spend over the last 1 h, 6 h, 24 h, 7 d or 30 d:

| Where | Charts | Who |
|---|---|---|
| Dashboard | utilisation, memory, queued jobs, recorded spend | everyone, scoped (below) |
| Job page | utilisation and memory of the job's pods | anyone who can see the job |
| Nodes page, "Show history" on a node | utilisation and memory per GPU | administrators |

Everything is read from Prometheus. Gryvia stores no history of its own, so how far back a chart goes is your
Prometheus retention. A time without a sample is a gap, and a chart without any sample says why. Nothing is
filled in with zeros.

## What you need

1. A Prometheus the gateway can reach: `apiGateway.prometheusUrl` (environment `PROMETHEUS_URL`, default
   `http://prometheus-operated.gryvia-system:9090`). The gateway sends no credentials with its queries.
2. For utilisation and memory, dcgm-exporter (`DCGM_FI_DEV_GPU_UTIL`, `DCGM_FI_DEV_FB_USED`, `DCGM_FI_DEV_FB_FREE`)
   **scraped by that Prometheus**. The chart installs the exporter (`dcgmExporter.enabled`) but no scrape
   configuration for it: add a scrape job or ServiceMonitor yourself.
3. For queued jobs and spend, the quota operator scraped (`monitoring.enabled=true` with the Prometheus Operator,
   or your own scrape job; see [observability.md](observability.md)).

## What the numbers mean

| Chart | Source | Limits |
|---|---|---|
| Utilisation | average of `DCGM_FI_DEV_GPU_UTIL` over the GPUs in scope | each point is the average over its step (at least 2 minutes) |
| Memory | used / (used + free) frame buffer, percent | as above |
| Queued jobs | sum of `gryvia_quota_queued_jobs` | only teams with a `GryviaQuota`; the highest value within each step |
| Recorded spend | `gryvia_usage_cost_total`, one line per currency | the running total of the usage records that exist, an estimate and not an invoice; it drops when old records are deleted |

Points are 1 min apart on 1 h, 5 min on 6 h, 15 min on 24 h, 1 h on 7 d and 4 h on 30 d.

## Scoping

- A tenant user's utilisation and memory cover the pods in their namespaces, queued jobs the quotas that cover
  those namespaces, and spend their own tenant.
- A job's history is read from the pods the job has **now**. A finished job whose pods were deleted shows no
  history, and earlier pods that were replaced under another name are not included. Samples from before the job
  was created are dropped.
- Node history matches the `Hostname` or `node` label of the DCGM series against the node's name. The chart's
  exporter sets `Hostname` from the node name; an exporter of your own must do the same.
- Time-sliced or MPS-shared GPUs report one value per physical GPU, and dcgm-exporter may not attribute it to
  every pod that shares it.

## API

`GET /api/metrics/history?metric=utilization|memory|queue|spend&range=1h|6h|24h|7d|30d[&job=NAME|&node=NAME]`

```json
{"metric": "queue", "range": "1h", "step": 60, "unit": "jobs", "from": 1790000000000, "to": 1790003600000,
 "available": true,
 "series": [{"name": "Queued jobs", "points": [{"t": 1790000000000, "v": 2}, {"t": 1790000060000, "v": null}]}]}
```

Without data: `{"available": false, "series": [], "reason": "..."}`. `job` and `node` apply to utilisation and memory
only; `node` is administrator only. Limited to 60 requests per minute per client.

## Not verified

The unit tests use fakes. The queries were also run once against a real Prometheus holding synthetic samples,
but never against dcgm-exporter, the quota operator's own metrics or real GPUs. The charts have not been looked at
in a browser.
