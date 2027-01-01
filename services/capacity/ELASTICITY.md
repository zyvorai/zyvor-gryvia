# Historical demand forecasting and benchmark-based GPU rightsizing

This capacity service extension complements the ai-operator's existing
checkpoint-gated elastic-training controller and gateway utilization advice.
It forecasts **one workload profile's whole-accelerator gang**, not aggregate
multi-tenant demand. It produces recommendations and admin-approved durable
burst intents, not live workload resizing.

## Forecast pipeline

Register an immutable per-tenant profile defining accelerator shape and
placement requirements, minimum/maximum gang size, sample cadence in UTC
seconds, even history length (6–48), forecast lead, requested duration,
headroom (basis points), approval cooldown, single-currency charge cap,
and elastic opt-in. Use a new profile identity when changing workload or
policy. Collect aligned demand and actual allocation counts from an
authenticated, trusted source. Demand means the total desired GPU count
for that one gang (including existing allocation), not GPU utilization,
not the sum of unrelated queued jobs, and not a measurement of throughput.

A forecast requires contiguous recent buckets. The estimator compares
medians of older and recent halves, projects nonnegative growth over the
lead window, floors the estimate at the recent peak, adds headroom and
applies the configured minimum. Estimates above the maximum are blocked,
not silently clipped. It is a deterministic heuristic; no measured
forecast accuracy, confidence interval or performance guarantee is claimed.
A downsize suggestion requires explicit elastic opt-in and three recent
consistent observations. This is a candidate for checkpoint and benchmarking,
not a release or automatic resize.

For growth, the existing federation and burst planners verify quota,
existing healthy capacity, data locality, provider offers, sovereignty,
lead time and budget. The proposed burst uses the **full** predicted gang,
not a scalar deficit split across pools. Existing holds remain intact;
a replacement gang may therefore be blocked by quota. If local capacity
already fits, no paid burst is offered. Approval is admin-only and rechecks
the exact telemetry fingerprint, eligibility and cooldown inside the same
SQLite transaction that creates the durable intent. Replaying an approved
proposal returns its existing intent. No tenant forecast incurs spend.
The provider worker and adapter still handle actual provisioning.

## Benchmark-based rightsizing

Report comparable independent trials for alternative whole-GPU counts under
the same workload/profile, exact SKU, resource shape, data, workload version,
traffic mix and test methodology. The profile ID is the operator's
attestation of comparability. Throughput is integral work units/second,
latency is p95 milliseconds, peak_memory/device_memory are MiB per GPU
(worst GPU peak). Each trial must last at least 60 seconds after warmup.
Include failed trials; do not cherry-pick successful runs.

Within the last seven days and up to 20 stored trials per count, a valid
baseline and every candidate require at least three successful trials,
all within requested minimum throughput, maximum p95 latency and maximum
memory-percentage SLO. A candidate must improve worst-case observed
GPU-seconds per work unit versus the baseline's best observed throughput.
Compare integer ratios without rounding; display rounded-up GPU-seconds
per 1,000 units. This is a compute efficiency proxy, not money saved.
Smaller configurations are ranked by that ratio. Recommendations require
elastic opt-in and still must be checkpointed and rebenchmarked under the
existing scheduler's safeguards. No Jobs, quotas or holds are changed.

## API

Authenticated JSON POST under /v1/elasticity/. Admin requests include tenant;
tenant-scoped forecast and rightsize requests infer ownership from token.

| Endpoint | Additional fields | Access |
|---|---|---|
| policy | profile, resource, sku, memory, regions, datasets, exclude_clusters, allow_spot, minimum, maximum, period, points, lead, duration, headroom_bps, cooldown, max_charge, elastic | admin |
| sample | profile, observed, demand, allocated | admin |
| forecast | profile | tenant/admin |
| approve | profile, proposal (forecast fingerprint) | admin |
| benchmark | profile, count, observed, throughput, latency, peak_memory, device_memory, duration, success | admin |
| rightsize | profile, current, min_throughput, max_latency, max_memory_bps | tenant/admin |

Samples must align to UTC epoch buckets and append monotonically.
Latest identical sample/trial replays are idempotent; conflicting or older
observations are rejected. Storage retains at most 96 buckets/profile and
20 trials/count. Server time bounds freshness; no client-supplied now.
The single-host capacity service uses its existing trusted admin/tenant
token model. Forecast telemetry and benchmark data are not collected
automatically; do not expose this development service publicly.

## Remaining integration

No live cloud SDK adapters, Kubernetes mutation, automatic checkpoint
restore, or real hardware/benchmark measurements are implemented in this
change. The existing elastic controller remains authoritative for workload
transitions. Production needs authenticated telemetry collectors, explicit
operator approval, validated cloud adapters and staging performance tests.
