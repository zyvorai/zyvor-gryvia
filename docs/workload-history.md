# Historical runtime estimates and adaptive GPU placement

Gryvia can learn from retained successful AIJobs without an external model
service or new CRD. All history features are opt-in and advisory.

## Opt in

Add a stable family label to each comparable training/evaluation job:

```yaml
metadata:
  annotations:
    gryvia.io/workload-family: llama-finetune-v3
    gryvia.io/placement-strategy: fragmentation
    gryvia.io/adaptive-fragmentation: "true"
spec:
  type: training
  gpus: 4
  gpuType: H100
  image: registry.example.com/train:v3
```

The example is an excerpt; use the usual AIJob manifest. Family values must
be DNS labels. Use a new family whenever the dataset, image contents, external
configuration, model architecture or training parameters change. Prefer image
digests to mutable tags. Runtime estimation can be used without fragmentation.

## Runtime and utilization recommendations

While pending or queued, inspect `status.conditions`:

* **WorkloadRuntimeEstimate**: empirical nearest-rank p50 and p90 of elapsed
  start-to-completion time, with sample count. At least three matching
  successful jobs are needed. A p90 is not a timeout, guarantee, or queue ETA.
* **WorkloadRightsizing**: if at least five matching successful runs each have
  a valid final utilization snapshot at or below 30%, and the job uses more
  than one device per node, flag a separate smaller-shape benchmarking
  opportunity. Missing, stale, nonfinite or out-of-range telemetry is not
  idle capacity. The snapshot must be within the run and five minutes of
  completion; it is not a sustained runtime average or a memory measurement.

Compare throughput, memory headroom, time-to-quality and collective
communication in a controlled experiment before decreasing resources. Gryvia
never changes the submitted specification, GPU count, deadline or reservation
as a consequence of these conditions.

Observations are same-namespace, explicitly family-tagged, exact accelerator
resource/model/isolation and exact declared spec for runtime estimates.
The latest 128 matching completions within 30 days are retained in the
calculation. Failed, retried, future-dated, zero-length and deleting jobs
are excluded, as are fractional, DRA, elastic, suspended and indefinite
workloads. The estimate relies on controller-reported timestamps and retained
specifications, not immutable execution traces. Later spec edits, mutable image
tags and external data changes can reduce accuracy. No sample names, commands,
environment variables or other workload details are included in the results.

## Adaptive fragmentation

With built-in fragmentation placement, the operator can derive width:weight
pairs from the latest 128 eligible successful wider jobs (2–1024 devices per
node), in the same namespace and accelerator resource/model/isolation;
these can belong to different opted-in families. After at least three
samples, retain up to 16 most frequent widths, breaking frequency ties toward
larger widths. Weight each by frequency × min(width, 8), bounded to 1000.
Placement uses the derived profile only for scoring. Existing device,
topology, capacity and reservation checks still apply.

The `AdaptiveFragmentation` condition records whether learned or default
weights were used and the sample count. A nonempty explicit
`gryvia.io/fragmentation-profile` always wins over the learned profile.
History read failures and cold starts use the existing default widths.

External Kueue/KAI/Volcano placement is not modified. Learned runtimes must
never be used as guaranteed release times by predictive backfill; that
feature still requires an enforced batch deadline.

## Operational limitations

No new permissions, metrics server or persistent store are required. Opted-in
pending/queued reconciliation reads retained AIJobs in that namespace from the
controller client; the sample window is bounded but the namespace list itself
is not. Job retention cleanup reduces evidence, and deleted history cannot be
reconstructed. Namespaces are the privacy boundary (not individual users
inside a shared namespace). After admission, conditions describe the decision
at scheduling time; they are not periodically refreshed for running jobs.

Test using:

```sh
cd operators/ai-operator
go test ./pkg/scheduler ./controllers ./pkg/webhook
```
