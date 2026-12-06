# GPU pool and multi-tenant GPUaaS roadmap for Gryvia

This document outlines practical, Kubernetes-native additions that strengthen Gryvia as a multi-tenant GPU platform. It focuses on pooling with controlled overcommit, stronger isolation options, and richer metering for fractional and inference workloads.

Gryvia already provides GPU-aware admission and placement, fractional GPU and MIG sharing, tenants with quotas and budgets, GPU-hour metering, a SKU catalog, and optional schedulers (KAI, Kueue, or the native queue). The proposals below close the most useful remaining gaps for higher utilization and clearer monetization without changing Gryvia’s operator-based design.

## Status

| Item | Status |
|---|---|
| `GryviaGpuPool` CRD + reconciler | Implemented (this PR) |
| Pool-aware placement via `gryvia.io/gpu-pool` annotation + `gryvia.io/pool` node label | Implemented (this PR) |
| Token metering (`GryviaUsageRecord` kind=tokens, InputTokens/OutputTokens) | Already present; LLM gateway writes records |
| SKU categories (dedicated / fractional / token / reserved) | Documented; extend catalog as needed |
| Finer-grained (per-minute) metering | Optional future; wall-clock GPU-hours + tokens cover the main cases |
| Themeable UI / self-service quota requests | Future |

## Capability map

| Desired capability | Gryvia today | Proposed / status |
|---|---|---|
| GPU pools with configurable sharing/overcommit ratio | Node-level placement + quotas; fractional GPU and MIG | `GryviaGpuPool` CRD with sharingRatio, isolation, overcommit |
| Dynamic fractional GPU with memory isolation + bursting | `--gpu 0.5`, MIG profiles, MPS option, time-slicing | Existing sharing policies; pools select them via sharingPolicyRef |
| Scheduler preferences for performance vs isolation | Built-in placement + KAI + Kueue + native | Pool isolation field + existing QoS on sharing policies |
| Token metering (per million tokens) | GPU-hour metering, SKU catalog, LLM gateway token usage | Already in `GryviaUsageRecord` (kind=tokens) |
| Per-minute fractional GPU billing | GPU-hour based | Optional proration later |
| Dedicated / fractional / reserved / token product types | SKU catalog + estimate invoices | Use SKU description + billingBasis; document packaging |
| Multi-tenant quotas and access control | `GryviaTenant` + namespace quotas + optional tenant RBAC | Pool allowedTenants |
| Container-first with optional VM integration | K8s Jobs/StatefulSets/InferenceServices/Workspaces | Unchanged |
| Self-service dashboard and API | Dashboard + API gateway | Future themeable UI |
| Recovery and operations | Checkpoint hooks, elastic training, reservations | Unchanged |
| Higher utilization via pooling + overcommit | Strong placement + elastic jobs | Pool sharingRatio + existing fractional/MPS/MIG |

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

Jobs opt into a pool with the annotation `gryvia.io/gpu-pool: shared-inference`. The AI operator adds `gryvia.io/pool=shared-inference` to the pod nodeSelector (nodes are labelled by the pool reconciler).

## Token metering

`GryviaUsageRecord` already supports `kind: tokens` with `inputTokens`, `outputTokens`, `model` and cost computed from token prices. The LLM gateway writes these records. SKUs can document a per-million-token rate in the description or via a future field.

## Next steps (after this PR)

1. Codegen + Helm CRD for `GryviaGpuPool`.
2. Label matched nodes with `gryvia.io/pool` from the pool reconciler (currently status only).
3. Wire pool capacity into the admission gate (soft/hard overcommit).
4. Optional per-minute proration for fractional jobs.
5. Dashboard pool view.

This keeps Gryvia’s deterministic, operator-based design while closing the practical gaps that matter for multi-tenant GPU utilization and monetization.
