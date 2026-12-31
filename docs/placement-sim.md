# Placement simulator (no GPUs needed)

`operators/ai-operator/cmd/placement-sim` runs a [Janus](https://github.com/zyvorai/janus)
cluster config and workload through the operator's real node-selection code
(`scheduler.FindOptimalNodesHeld`) using an isolated fake Kubernetes client.
No live cluster is modified.

```bash
cd operators/ai-operator
go run ./cmd/placement-sim -config ../../examples/placement-sim/fragmentation-cluster.yaml
go run ./cmd/placement-sim -config ../../examples/placement-sim/fragmentation-cluster.yaml -compare
go run ./cmd/placement-sim -config ../../examples/placement-sim/fragmentation-cluster.yaml -compare -json -trace
```

Use `-strategy spread|pack|compact|fragmentation` for a single policy,
`-compare` to replay all four independently, or `-backfill=false` to block
at the FIFO head. `-fragmentation-profile '2:1,4:2,8:4'` supplies weighted
per-node future widths and applies the same diagnostic widths to all policies.
`-json -trace` includes per-job placement, start/end and first forecast.

## What it models

- Whole GPU or explicit MIG-profile device counts; NVIDIA, AMD and Intel exact
  device-plugin resource pools. Each simulated node represents one homogeneous
  resource pool, not mixed hardware on the same node.
- Arrival-order queue, optional backfill, and fixed workers on distinct nodes.
  Statically impossible jobs do not block the rest of a FIFO.
- Explicit `nodes` and `gpus_per_node` (product must equal `gpu_count`), or
  inferred equal-size workers when a job exceeds the largest compatible node.
  An inferred request of five GPUs on two four-GPU nodes reserves all eight
  GPUs, matching the equal-size distributed Job template, rather than charging
  only one GPU on the final worker.
- Optional `gpu_profile` and `required_topology: rack|ib-block` for fixed
  multi-node jobs. A required domain must be satisfied.
- GPU memory violations as a reported diagnostic, not a constraint.

The optional node fields are `accelerator_resource`, `rack` and `ib_block`;
the optional job fields are `accelerator_resource`, `gpu_profile`, `nodes`,
`gpus_per_node` and `required_topology`. Resource defaults to NVIDIA whole
GPUs. Explicit MIG profile resource names (such as `nvidia.com/mig-1g.10gb`)
are modeled as their own pool of indivisible devices. Mixed profiles on a node,
duplicate IDs, non-finite times, invalid counts and unknown strategies are
rejected instead of producing misleading output.

## Metrics and interpretation

| Metric | Meaning |
|---|---|
| Makespan | Simulated seconds from zero to the last event |
| Mean, P50, P95, max wait | Arrival-to-start times of completed jobs; nearest-rank percentiles |
| Peak queued | Maximum waiting jobs after each dispatch pass |
| GPU utilization | Reserved device-seconds / total device-seconds; not compute utilization |
| Resource utilization | Occupancy for each exact resource pool, avoiding equivalence assumptions between vendors or MIG profiles |
| Overreserved GPU-seconds | Extra physical device reservation due to equal-size inferred workers |
| Stranded device-seconds | Time integral of `free_on_node mod width` for each resource and width |
| No-fit seconds | Time with aggregate free capacity at least the width, but no node with that width |
| Forecast MAE | Mean absolute error between the first blocked-job start forecast and actual start |

Forecasts simulate releases of currently running jobs only, one timestamp at
a time. Future arrivals and subsequent backfill can move the actual start.
No-fit windows and stranded fractions are capacity diagnostics even when
there is no waiting job; widths overlap and must not be added together.
The aggregate GPU-utilization value equally counts modeled device units;
compare resource-specific occupancy for mixed-vendor/MIG simulations.

The included two-node example is a hand-computable regression scenario.
Two 1-GPU jobs run for 100 seconds and a 4-GPU job arrives at second 1 for 10
seconds. The existing spread score puts the small jobs on different nodes;
the expected makespan is 110 seconds. Pack/fragmentation can preserve the
second full node, yielding an expected makespan of 100 seconds. These are
expected simulator results, not measured hardware speedups.

## Limits

Simulation does not model physical topology runtime penalties, DRA allocation,
fractional device sharing, preemption, gang timeouts, live GPU telemetry,
inference serving, actual contention or kube-scheduler's full predicates.
All runtimes are supplied by the user. The simulator assumes the recommended
nodes actually receive the workers; live fragmentation preference is soft
affinity unless pinned and does not enforce distinct worker nodes. Historical
Janus comparisons may change because the simulator now reserves full inferred
worker shapes instead of undercounting the remainder.

To replay a live Gryvia cluster in Janus under other scheduling policies, see
[Replaying a Gryvia cluster in Janus](janus-export.md). This checks placement
heuristics, not NCCL, RDMA, eBPF or training performance, which need hardware.
