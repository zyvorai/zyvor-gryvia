# GPU fleet intelligence

The admin-only GPU operations gateway adds four endpoints. The live report
consumes the node annotations published by [fleet placement](gpu-fleet-placement.md);
the three planners are deterministic dry runs with supplied data. They do not
write Kubernetes objects or send GPU commands.

## Live fleet report

`GET /api/gpu-operations/live-fleet`

Lists nodes and all namespaces' pods with bounded pagination and a 30-second
listing deadline. It reports advertised whole NVIDIA GPU allocatable units,
bound requests, over-requested units, readiness/cordon state and fresh thermal
observations for each node. It includes bound Pending and terminating pods,
excludes terminal pods, and accounts for init peaks, restartable init
sidecars, and pod overhead. Missing or invalid device quantities cause an
error rather than a partial report. Fresh observations use the same 120-second
validity window and physical-device scope as the scheduler.

The two API lists are not atomic; unrequested capacity is not a reservation
or proof of feasibility. No scheduler holds, DRA claims, MIG resources, taints,
affinity or gang constraints are accounted for. Time-sliced nodes may advertise
virtual units in the allocatable total; their physical telemetry is excluded.
The response exposes node names and aggregate request counts, not pod identities
or specifications. All endpoints require the existing administrator role.

## Historical risk evidence

`POST /api/gpu-operations/fleet-risk`

Provide a single physical device's ordered samples **from one boot epoch**.
Counters must count uncorrected ECC and XID events cumulatively; a raw DCGM XID
code is not an event counter. Time is Unix seconds; samples must be at least one
second apart and within the caller's maximum gap. Temperature uses Celsius.

```json
{
  "samples": [
    {"timestamp": 1000, "temperature_c": 60, "ecc_uncorrected_total": 0, "xid_events_total": 0},
    {"timestamp": 1060, "temperature_c": 65, "ecc_uncorrected_total": 0, "xid_events_total": 0},
    {"timestamp": 1120, "temperature_c": 70, "ecc_uncorrected_total": 0, "xid_events_total": 0}
  ],
  "horizon_seconds": 900,
  "thermal_limit_c": 85,
  "max_gap": 120
}
```

Median pairwise temperature slopes and sustained rising samples enable a
threshold-crossing scenario. Counter increases and already-exceeded temperature
limits are explicit review signals; counter resets and gaps are rejected.
No evidence in a window does not mean a healthy device. The result supplies
no calibrated hardware failure probability. This endpoint does not gather
device history itself; feed it authenticated, current collector records.

## Capacity forecast

`POST /api/gpu-operations/fleet-forecast`

Supply one resource and compatibility pool's ordered samples of actual occupied
and **non-overlapping** queued GPU demand, current allocatable capacity, and
optional reserve. For example:

```json
{
  "samples": [
    {"timestamp": 1000, "allocated": 2, "queued": 0},
    {"timestamp": 1060, "allocated": 3, "queued": 1},
    {"timestamp": 1120, "allocated": 4, "queued": 2}
  ],
  "capacity": 8,
  "horizon_seconds": 120,
  "reserve": 1
}
```

The target is the larger of observed peak/current demand and positive median
slope projected over the horizon, plus reserve. The result recommends
additional capacity, never an automatic shrink. It does not model job duration,
GPU model substitution, cloud procurement or forecasting confidence intervals.
Use representative sampling windows; short windows can amplify transient demand.

## Checkpoint-aware evacuation and consolidation

`POST /api/gpu-operations/fleet-rebalance`

Supply `nodes`, `workloads` and `now` (Unix seconds), optionally
`checkpoint_max_age`, `reserve_per_node`, and `max_sources`.

- Node fields: `id`, `pool` (compatible physical GPU and topology class),
  `capacity`, `used`, `state` (healthy/at-risk/unknown), `power_w`,
  `power_limit_w`, `drain_allowed`, `destination_allowed`,
  `inventory_complete`. Watts represent the GPU draw or caller-defined
  consistently scoped budget, not facility energy.
- Workload fields: `uid`, `node`, `gpus`, `estimated_incremental_w`,
  `allowed_nodes`, `disruption_allowed`, and checkpoint
  `{verified, workload_uid, sha256, created_at}`. Allowed destinations and
  checkpoint verification must be established by the caller; these are not
  authentication or proof of restoreability.

Risk evacuation takes precedence over consolidation. Each source plan is
transactional: if any move cannot fit explicit destination eligibility, pool,
GPU headroom, per-node reserve and destination power budget, all of that
source's provisional moves are discarded. Capacity and watts are deducted
across successful plans; a receiving node cannot subsequently be evacuated.
Incomplete source accounting, missing or stale checkpoints, and denied
disruption block the entire source. Healthy consolidation requires a projected
GPU draw reduction **conditional** on source power-off. No power-off or
eviction is attempted. Before any execution, recheck checkpoint ownership and
integrity, PDBs, job/gang constraints, topology, storage, device availability
and destination reservations, using the existing remediation/checkpoint
mechanisms. Operator approval remains required.

Pure planner tests:

```sh
cd services/api-gateway
python -m unittest test_fleet_planner test_gpu_operations_planner
```
