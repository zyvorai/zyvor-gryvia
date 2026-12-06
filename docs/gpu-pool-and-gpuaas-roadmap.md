# GPU pool and multi-tenant GPUaaS roadmap for Gryvia

This document outlines practical, Kubernetes-native additions that strengthen Gryvia as a multi-tenant GPU platform. It focuses on pooling with controlled overcommit, stronger isolation options, and richer metering for fractional and inference workloads.

Gryvia already provides GPU-aware admission and placement, fractional GPU and MIG sharing, tenants with quotas and budgets, GPU-hour metering, a SKU catalog, and optional schedulers (KAI, Kueue, or the native queue). The proposals below close the most useful remaining gaps for higher utilization and clearer monetization without changing Gryvia’s operator-based design.

## Capability map

| Desired capability | Gryvia today | Proposed addition |
|---|---|---|
| GPU pools with configurable sharing/overcommit ratio (1x–10x+) | Node-level placement + quotas; fractional GPU and MIG | New `GryviaGpuPool` CRD grouping nodes/GPUs, with `sharingRatio`, isolation mode (MIG/MPS/time-slice) and soft/hard overcommit |
| Dynamic fractional GPU with memory isolation + bursting | `--gpu 0.5`, MIG profiles, MPS option, time-slicing via NVIDIA GPU Operator | Extend placement and admission to consult pools; document and test isolation modes; optional soft overcommit beyond physical count with admission controls |
| Scheduler preferences for performance vs isolation | Built-in placement + KAI (fractions/gangs) + Kueue + native queue | Pool-aware scoring in the AI operator; optional preference for isolation strength |
| Token metering (per million tokens) | GPU-hour metering, SKU catalog, LLM gateway token usage | First-class token usage records and SKU rates; invoice line items for inference |
| Per-minute fractional GPU billing | GPU-hour based | Optional finer-grained usage records or proration for fractional jobs |
| Dedicated / fractional / reserved / token product types | SKU catalog + estimate invoices | SKU categories and documentation for packaging different service levels |
| Multi-tenant quotas and access control | `GryviaTenant` + namespace quotas + optional tenant RBAC | Pool-level access policies; extend tenant model if needed |
| Container-first with optional VM integration | K8s Jobs/StatefulSets/InferenceServices/Workspaces; VM path via Zyvor FluxVM/Kairon | Keep K8s-first; document integration points with VM orchestration |
| Self-service dashboard and API | Dashboard + API gateway with admin/tenant roles | Themeable UI, self-service quota requests, clearer consumption views |
| Recovery and operations | Checkpoint hooks, elastic training, reservations | Document and harden existing recovery paths |
| Cross-cluster capacity | MultiKueue federation | Future capacity marketplace if needed |
| Higher utilization via pooling + overcommit | Strong placement + elastic jobs; depends on sharing mode | Pool + controlled overcommit closes most of the gap |

## Proposed first implementation: GryviaGpuPool

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaGpuPool
metadata:
  name: shared-inference
spec:
  nodeSelector:
    gryvia.io/gpu: a100
  sharingRatio: 2.0          # allow up to 2x physical GPUs via fractional/MPS
  isolation: mps             # mig | mps | time-slice | dedicated
  overcommit: soft           # soft (admission warning) | hard (reject) | none
  maxVGpusPerCard: 8
  allowedTenants: ["*"]      # or specific list
status:
  physicalGPUs: 16
  allocatedVGpus: 22
  utilization: 0.72
```

- AI operator placement consults matching pools.
- Admission gate enforces sharing ratio and isolation.
- Quota operator can meter against pool capacity.
- Compatible with existing KAI/Kueue/native backends.

## Token and finer-grained metering

- Extend `GryviaUsageRecord` (or add `GryviaTokenUsageRecord`) for input/output tokens.
- SKU field for `perMillionTokens` rate.
- LLM gateway already tracks token usage; persist it as billable records.
- Dashboard and invoice views show token + GPU-hour lines.

## What stays out of scope for core Gryvia

- Full software-defined GPU hypervisor with proprietary virtualization.
- External demand marketplace or capacity trading network.
- Deep white-label multi-product billing integrations. Gryvia already has estimate invoices and a webhook seam.
- Bare-metal and KVM as first-class products (Gryvia remains Kubernetes-native; integrate with the Zyvor VM stack).

## Next steps

1. Review and refine this roadmap.
2. Implement `GryviaGpuPool` CRD + controller skeleton (gpu-operator or ai-operator).
3. Wire pool awareness into placement and admission.
4. Add token metering path from LLM gateway to usage records.
5. Update GPU-as-a-Service guides and SKU examples.
6. Validate on kind (CPU stand-ins) then real GPU hardware per `docs/gpu-validation.md`.

This keeps Gryvia’s deterministic, operator-based design while closing the practical gaps that matter for multi-tenant GPU utilization and monetization.
