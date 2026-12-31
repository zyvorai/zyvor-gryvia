# Native queue scheduler

An opt-in, in-tree admission gate for `GryviaAIJob`: queue guarantees and ceilings with borrowing, atomic
gang admission and conservative priority preemption, with fractional GPU requests accounted in milli-GPUs. It is off by default; with the flag off, behaviour is unchanged.

Status: **alpha, opt-in.** The engine and the gate are unit-tested against fake clients (`go test
./pkg/scheduler ./controllers`). It has not been verified on real GPUs, and its end-to-end behaviour on a
cluster is not covered by a CI workflow yet. Kueue stays the supported production path for gang admission
([kueue-integration.md](kueue-integration.md)); pick one, they are mutually exclusive.

## What it does

| Capability | Behaviour |
|---|---|
| Fair-share accounting | Per-queue usage, guarantee and weighted dominant share are computed (`used / guarantee`, divided by `weight`, halved while under guarantee). The gate orders waiting jobs by priority, weighted share and FIFO (job ID breaks timestamp ties); it also orders preemption victims |
| Guarantees and ceilings | `guaranteeGPU` is the queue's entitlement, `maxGPU` a hard cap (0 = none) |
| Borrowing | A queue with `borrow: true` may exceed its guarantee into idle capacity; with `borrow: false` it is held at the guarantee |
| Gang admission | The gate reserves the full declared replica shape. The engine can plan elastic minimums, but the gate holds partial plans until workload resizing can consume them safely |
| Priority preemption | A higher `spec.priority` job may evict lower-priority allocations that are explicitly marked preemptible. Equal or higher priority is never evicted, and another queue's guarantee is preserved |
| Fractional GPU | `gryvia.io/gpu-share` requests part of a GPU; accounted in milli-GPU (1 GPU = 1000) |

Waiting jobs are ordered before each admission, independently of reconcile order. The gate skips candidates whose quota/gang plan cannot be admitted, so an oversized head does not block smaller fitting jobs. Already-admitted Pending jobs retain their reservation while placement retries. This ordering checks cluster capacity and queue policy; it does not guarantee that a candidate's exact node requirements fit.

What it does **not** do: backfill by predicted duration, hard admission limits for CPU/RAM/VRAM, or time-sliced fairness. It remains an opt-in Kubernetes admission gate, not a macOS/Metal runtime.

GPU jobs fail closed when policy, queue identity, active allocation accounting or capacity reads cannot be validated: they stay native-Queued with a reason and retry every 15 seconds. CPU-only jobs bypass the GPU queue gate. Fixing the policy releases held jobs normally; running jobs are unaffected by this Pending-job gate.

## Enable it

Helm:

```bash
helm upgrade --install gryvia ./helm/gryvia -n gryvia-system \
  --set aiOperator.nativeQueueScheduler=true
kubectl apply -f deploy/native-scheduler-config.yaml
```

Or the operator flag `--native-queue-scheduler=true`. Setting it together with `--kueue-integration` (or
`aiOperator.kueueIntegration`) is rejected at start-up / template time.

## Define queues

Policy is read from the ConfigMap `gryvia-native-scheduler` in `gryvia-system`, key `policy.yaml`. GPU values
are **milli-GPU** (8000 = 8 GPUs). It is re-read on every admission decision, so edits apply without a
restart.

```yaml
apiVersion: v1
kind: ConfigMap
metadata: {name: gryvia-native-scheduler, namespace: gryvia-system}
data:
  policy.yaml: |
    queues:
      - name: research
        guaranteeGPU: 8000
        maxGPU: 16000
        weight: 1
        borrow: true
      - name: production
        guaranteeGPU: 8000
        maxGPU: 32000
        weight: 2
        borrow: true
```

## Department and team hierarchies

Set an optional `parent` on a queue to group teams under an organizational quota.
Internal queues are accounting groups, not submission targets. All ancestors' GPU
ceilings and borrowing policies apply to each descendant; usage includes every
active reservation in their subtrees. Cycles, unknown parents and allocations from
removed queues fail closed. Keep old queues configured until their jobs finish.

```yaml
queues:
  - name: engineering
    guaranteeGPU: 8000
    maxGPU: 16000
    borrow: true
  - name: vision
    parent: engineering
    guaranteeGPU: 4000
    borrow: true
  - name: language
    parent: engineering
    guaranteeGPU: 4000
    borrow: true
```

Priority remains the first ordering criterion. At equal priority, compare weighted
GPU shares at the first differing ancestor; hierarchical share ties are resolved
by queue name, then FIFO within a queue. Flat policies retain share/FIFO ordering.
Preemption in hierarchical policies protects every affected ancestor's guarantee
(or existing usage if already below guarantee), crediting the incoming minimum
allocation to shared ancestors. Admission does not preempt to make space under
an already exhausted quota. The default remains GPU-only accounting; opt into multi-resource ordering below.

## Multi-resource fair-share and backfill protection

The optional top-level `dominantCapacity` enables weighted dominant-resource
ordering. Each queue's share is the maximum of its aggregate GPU, CPU, RAM or
declared VRAM usage divided by the configured common resource capacity, divided
by queue weight. Priority still sorts first; hierarchy is respected.

```yaml
dominantCapacity:
  gpuMilli: 8000
  cpuMilli: 64000
  memoryMiB: 262144
  vramMiB: 640000
backfillHoldAfter: 1h
queues:
  - name: research
    guaranteeGPU: 4000
    borrow: true
  - name: production
    guaranteeGPU: 4000
    borrow: true
```

These denominators are administrator-maintained, not discovered physical
capacity. If set, GPU must be positive; zero other dimensions are ignored.
CPU/RAM are trainer pod requests (limits as fallback), multiplied by the full
reserved replica count. VRAM is declared MiB per pod using
`gryvia.io/gpu-memory`. Missing requests count as zero; sidecars, CPU-only
jobs, node overhead and measured utilization are not counted. This affects
ordering and victim fairness tie-breaking only; GPU admission caps still apply,
and Kubernetes/runtime enforce actual resource placement and isolation.

An optional `backfillHoldAfter` (Go duration, zero disables it) stops accepting
later queued candidates behind an aged, aggregate-capacity-blocked job. Jobs
that cannot fit total advertised GPU capacity or current queue caps are skipped.
This is a conservative anti-starvation guard, not a predicted start-time
scheduler: it can idle GPUs and does not guarantee node fit or release time.
Existing admitted jobs are not affected. Without these settings, historical
GPU-only ordering and backfill behavior remain unchanged.

## Submit jobs

A job's queue is, in order: annotation `gryvia.io/native-queue`, `spec.queueName`, then the job's namespace.
The queue must exist in the policy.

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaAIJob
metadata:
  name: train-a
  annotations:
    gryvia.io/native-queue: research
    gryvia.io/native-preemptible: "true"   # may be evicted by higher-priority work
spec:
  type: training
  image: registry.example/train:1
  gpus: 2
  priority: 0
```

| Setting | Where | Meaning |
|---|---|---|
| `gryvia.io/native-queue` | annotation | Queue name |
| `gryvia.io/native-preemptible` | annotation | `"true"` allows this job to be a preemption victim (default: never preempted) |
| `spec.priority` | spec | Higher wins; only strictly lower-priority preemptible jobs can be evicted |
| `spec.distributed.nodes` / `gpusPerNode` | spec | Gang size and GPUs per member |
| `gryvia.io/gpu-share` | annotation | Fraction or count, e.g. `0.25`, `0.5`, `2` |
| `gryvia.io/gpu-memory` | annotation | GPU memory MiB (picks a MIG profile; with MPS, becomes the client's device-memory limit) |
| `gryvia.io/gpu-isolation` | annotation | `auto` (default), `full`, `mig`, `mps`, `dra` |
| `gryvia.io/mig-profile` | annotation | Explicit MIG profile, e.g. `1g.10gb` |

## Job lifecycle with the gate on

1. New job: `Pending`. The gate computes free GPUs (sum of node allocatable `nvidia.com/gpu`, minus
   milli-GPU held by `Scheduling`/`Running` jobs, admitted `Pending` jobs and native preemption victims still draining).
2. **Admitted:** condition `NativeAdmitted=True`, the job proceeds to placement as usual.
3. **Not admissible now** (queue max exceeded, gang does not fit, no safe preemption plan): phase `Queued`,
   condition `NativeQueued=True`, message says why, event `NativeQueued`. `status.queueExplanation` is
   set too: the reason as `category` (for a job that does not fit, `QuotaExhausted` or `InsufficientCapacity`), and
   the queue's guarantee, GPUs in use and borrowed when the queue has a policy. It is re-evaluated every 15
   seconds and released back to `Pending` when it fits.
4. **Preemption:** chosen victims are set to `Preempted` (event `NativePreempted`) with
   `NativePreemptionDraining=True`; teardown retains their reservations until the owned workload and nonterminal
   pods disappear. The requester stays queued and is replanned on the next admission attempt.
5. **Fail-closed:** missing/invalid policy, unknown queues and unreadable capacity/accounting hold GPU jobs in `Queued` with a `NativeQueued` reason. No new workload is created. CPU-only jobs bypass this GPU gate.

```bash
kubectl get gryviaaijob -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,MSG:.status.message
kubectl describe gryviaaijob train-a        # conditions and NativeQueued / NativePreempted events
```

## Checkpoint-aware preemption (opt-in)

With the checkpoint guard enabled, native preemption remains disabled by
default. Set the top-level `checkpointPreemption: true` in
`gryvia-native-scheduler`'s `policy.yaml` to enable guarded reclaim:

```yaml
checkpointPreemption: true
queues:
  - name: research
    borrow: true
    maxGPU: 16000
  - name: production
    borrow: true
    maxGPU: 16000
```

Run the ai-operator with both the native scheduler and checkpoint guard enabled.
Victims must be running, lower priority, explicitly native-preemptible, and
have an injected guard with its owned status ConfigMap. Unguarded or
non-running allocations are excluded from guarded victim selection. The
requester waits in `PreemptionCheckpointPending`; each selected victim
receives a checkpoint request scoped to the requester UID/generation and victim
UID. An existing open resize or guard request is not overwritten. Every victim
must report a later commit timestamp and an advanced step; completed reports
older than five minutes are refreshed. No checkpoint timeout forces eviction.
The trainer must implement the checkpoint status protocol.

After all reports are ready, each victim is revalidated, including its
allocation and priority, with an optimistic-lock status update. Each remains
allocated and non-preemptible during background teardown. The requester waits
until the scheduler can recompute capacity after drain; other preemption plans
are held while native victims drain. This drain accounting also applies to
ordinary native preemption when the checkpoint guard is off.

These are cooperating trainer reports, not independent storage verification.
Preemption remains terminal for the victim (PVC retained); automatic requeue
or resume is not implemented. There is no cross-object atomic eviction
transaction: if one status update conflicts, already-started drains finish and
the scheduler replans. A non-reporting trainer can delay ordered admissions;
operators can cancel the requester or disable guarded preemption (which
disables preemption while the guard remains active). No hardware validation yet.


## Deadline ordering and predictive backfill (opt-in)

In the native scheduler ConfigMap's `policy.yaml`, optionally set:

```yaml
deadlineOrdering: true
predictiveBackfill: true
backfillSafetyMargin: 5m
backfillHoldAfter: 30m
```

Keep the existing queues in the same policy. Set
`gryvia.io/queue-deadline: "2027-01-01T12:00:00Z"` on a pending
GryviaAIJob to request a desired **start** time. When deadline ordering is
enabled, priority remains first; within a priority, dated work sorts by earliest
deadline before undated work, then ordinary fair share and FIFO break ties.
This changes fairness ordering only when enabled; it does not raise priority,
cancel late jobs, or guarantee an SLA. A malformed timestamp queues only
that workload as invalid.

Predictive backfill forecasts the first full, non-preempting admission of a
blocked head using actual owned, running Kubernetes Jobs' start times and
activeDeadlineSeconds. It includes the configured safety margin (default 5m).
Unknown, suspended, overdue, and draining allocations remain occupied in
the forecast. Releases at the same instant are accounted together and ancestor
queue caps are rechecked. The predictor never frees actual allocations.

When a head has a forecast, later work may pass only if its full admission
needs no eviction and it is a new, unsuspended batch Job with a finite
`spec.timeout` whose nominal runtime plus the margin fits the window.
Services, existing Jobs, and unknown runtimes cannot pass that forecast;
`PredictiveBackfillHeld` explains an excluded job. If no forecast is possible,
the ordinary queue rules (including the optional aged-head hold) apply.

This is advisory, aggregate GPU/quota estimation, not a node or topology
reservation. Job start delays, suspension, edits, retries, termination delays,
and concurrent reconciles can invalidate estimates. It is not a hard start-time
guarantee. Capacity and quotas are always checked again on each reconcile.
Both options default to false; no CRD migration is needed.

## Fractional GPUs

The scheduler accounts `0.25 GPU` as 250 milli-GPU, but isolation is delegated to the runtime:

| Mode | Result on the pod | Isolation |
|---|---|---|
| `full` | `nvidia.com/gpu: N` | whole device |
| `mig` | `nvidia.com/mig-<profile>: 1` | hardware partition, needs a MIG-enabled node |
| `mps` | `nvidia.com/gpu: 1` + `CUDA_MPS_ACTIVE_THREAD_PERCENTAGE`, and `CUDA_MPS_PINNED_DEVICE_MEM_LIMIT=0=<MiB>M` when `gpu-memory` is set | compute share and, with `gpu-memory`, a per-client memory limit; both are honoured only when an MPS control daemon serves the GPU (not verified on GPUs) |
| `dra` | `gryvia.io/dra-milli-gpu` annotations only | needs a DRA driver to create the claim |

`auto` picks `full` for whole GPUs, otherwise MPS. The controller does not pass node labels at template
time yet, so `auto` never selects MIG or DRA by itself: set `gryvia.io/gpu-isolation` explicitly.

## Limits and known gaps

- Capacity is read from the requested node allocatable accelerator resource. A node with no matching resource contributes 0, so on a
  GPU-less cluster every GPU job queues unless you advertise capacity yourself.
- Checkpoint-aware preemption is opt-in and depends on the trainer reporting a fresh committed step. The gate never forces an unconfirmed guarded eviction.
- `crds/patches/gryviaaijob-native-scheduler.jsonpatch.yaml` is a reference for promoting `gpuShare`,
  `gpuIsolation` and `minAvailable` to typed spec fields; the annotations above are what the code reads today.
- Placement is unchanged: a job the gate admits can still wait in `Pending` if no node fits.
- Partial elastic admission is held until the full declared shape fits; the current builder cannot apply the engine's partial replica allocation safely. This prevents launching beyond queue ceilings.
- Not validated on GPU hardware.

## Troubleshooting

| Symptom | Cause |
|---|---|
| Job stays `Pending`, no `NativeAdmitted` | Gate off (check the ai-operator args for `--native-queue-scheduler=true`) or not reached |
| `NativeQueued` with `NativePolicyUnavailable` | ConfigMap `gryvia-native-scheduler` missing or `policy.yaml` invalid |
| `NativeQueueUnknown` | Queue not defined in the policy |
| Everything `Queued: insufficient capacity` | No node advertises `nvidia.com/gpu`, or capacity is fully used and nothing is preemptible |
| Preemption never happens | Victims need `gryvia.io/native-preemptible: "true"` and strictly lower `spec.priority`; checkpoint guard defers it unless `checkpointPreemption` is enabled and every victim reports a fresh commit |

## Opt-in fresh telemetry ranking

Set `gryvia.io/live-telemetry: "true"` on a `GryviaAIJob` to add up to 25 advisory placement points through `LiveTelemetryScore`. Default placement is unchanged. Nodes must have both labels `gryvia.io/gpu-utilization` and `gryvia.io/gpu-memory-used-percent` (finite 0..100), and annotation `gryvia.io/telemetry-observed-at` (RFC3339, no more than 60 seconds old and not in the future). Optional NVLink/RDMA/storage health labels must be valid if present. Missing, stale or invalid observations contribute zero points and never change admission capacity.

An external collector must publish these observations; this change does not add a DCGM scraper. Runtime/hardware validation is still required before relying on the ranking.

## Multi-vendor device pools

Set `gryvia.io/accelerator-resource` to `nvidia.com/gpu`, `amd.com/gpu`,
`gpu.intel.com/i915` or `gpu.intel.com/xe` for exact whole-device allocation.
Native capacity, preemption and placement holds are scoped to the selected
resource; quotas remain shared across device pools. Explicit MIG profiles use
their advertised slice resource. DRA claim-template allocation is available
for built-in Kubernetes batch scheduling. Native DRA inventory admission is
opt-in using the `draDrivers` allowlist and supports exclusive node-local
whole-device driver-only classes; Kubernetes still performs allocation.
See [accelerator allocation](https://github.com/zyvorai/zyvor-gryvia/blob/main/docs/accelerator-allocation.md)
for setup, compatibility restrictions and examples.
