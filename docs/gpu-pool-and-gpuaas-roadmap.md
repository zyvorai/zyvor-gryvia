# GPU pool and multi-tenant GPUaaS roadmap for Gryvia

This document outlines practical, Kubernetes-native additions that strengthen Gryvia as a multi-tenant GPU platform. It focuses on pooling with controlled overcommit, stronger isolation options, and richer metering for fractional and inference workloads.

Gryvia already provides GPU-aware admission and placement, fractional GPU and MIG sharing, tenants with quotas and budgets, GPU-hour metering, a SKU catalog, and optional schedulers (KAI, Kueue, or the native queue). The proposals below close the most useful remaining gaps for higher utilization and clearer monetization without changing Gryvia’s operator-based design.

## Status

| Item | Status |
|---|---|
| `GryviaGpuPool` CRD + reconciler | Implemented |
| Helm CRD manifest (`helm/gryvia/crds/gryvia.io_gryviagpupools.yaml`) | Implemented |
| Pool-aware placement via `gryvia.io/gpu-pool` annotation + `gryvia.io/pool` node label | Implemented |
| Soft/hard overcommit check in admission gate | Implemented (hard rejects, soft warns) |
| Token metering (`GryviaUsageRecord` kind=tokens) | Already present |
| SKU categories | Documented |
| Dashboard pool view | Implemented |
| Finer-grained per-minute metering | Implemented (SKU billingGranularity) |

## Capability map

| Desired capability | Gryvia today | Status |
|---|---|---|
| GPU pools with configurable sharing/overcommit ratio | Node-level placement + quotas | `GryviaGpuPool` CRD + reconciler |
| Dynamic fractional GPU with memory isolation | `--gpu 0.5`, MIG, MPS, time-slicing | Existing sharing policies; pools can reference them |
| Pool-aware placement | Built-in + KAI/Kueue/native | Annotation + node label |
| Overcommit enforcement | Quotas/budgets | Admission gate checks pool effective capacity |
| Token metering | GPU-hour + LLM gateway | `GryviaUsageRecord` kind=tokens |
| Multi-tenant access | Tenants + RBAC | Pool `allowedTenants` |
| Higher utilization | Placement + elastic | Pool sharingRatio |

## GryviaGpuPool

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaGpuPool
metadata:
  name: shared-inference
spec:
  nodeSelector:
    gryvia.io/gpu-type: a100
  sharingRatio: 2.0
  isolation: mps
  overcommit: soft
  maxVGpusPerCard: 8
  allowedTenants: ["*"]
  sharingPolicyRef: shared-mps
```

Jobs opt into a pool with the annotation `gryvia.io/gpu-pool: shared-inference`. The AI operator adds `gryvia.io/pool=shared-inference` to the pod nodeSelector. The pool reconciler labels matched nodes. Admission rejects (hard) or warns (soft) when the job would exceed effective capacity.

## Token metering

`GryviaUsageRecord` supports `kind: tokens` with `inputTokens`, `outputTokens`, `model` and cost. The LLM gateway writes these records.

## Remaining

- Full controller-gen regeneration of deepcopy (run `controller-gen` in operators/quota-operator and gpu-operator after type changes).
- Optional UI display of billingGranularity and isolation mode in Catalog / Pools pages.
- Stronger documentation and examples for isolation modes (MIG / MPS / time-slice) with pools.

This keeps Gryvia’s deterministic, operator-based design while closing the practical gaps that matter for multi-tenant GPU utilization and monetization.
