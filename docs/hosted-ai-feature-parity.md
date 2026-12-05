# Hosted.ai feature parity for Gryvia

This document maps the main capabilities of [Hosted.ai](https://www.hosted.ai) (a commercial neocloud / GPUaaS commerce platform) to Gryvia and proposes concrete, K8s-native additions that close the highest-value gaps.

Hosted.ai focuses on software-defined GPU virtualization, pooling with overcommit, multi-tenant isolation, and five revenue streams (tokens, fractional vGPU, on-demand, short-term, offtake) plus a demand network. Gryvia is a Kubernetes-native control plane for GPU-aware admission, placement, fractional/MIG sharing, tenants, quotas, metering and optional schedulers (KAI, Kueue, native).

## Capability map

| Hosted.ai capability | Gryvia today | Proposed addition |
|---|---|---|
| GPU pools with configurable sharing/overcommit ratio (1x–10x+) | Node-level placement + quotas; fractional GPU and MIG | New `GryviaGpuPool` CRD grouping nodes/GPUs, with `sharingRatio`, isolation mode (MIG/MPS/time-slice) and soft/hard overcommit |
| Dynamic software-defined vGPU with memory isolation + bursting | `--gpu 0.5`, MIG profiles, MPS option, time-slicing via NVIDIA GPU Operator | Extend placement and admission to consult pools; document and test isolation modes; optional soft overcommit beyond physical count with admission controls |
| Task scheduler with temporal scheduling and performance vs security optimization | Built-in placement + KAI (fractions/gangs) + Kueue + native queue | Pool-aware scoring in the AI operator; optional preference for isolation strength |
| Token metering (per million tokens) | GPU-hour metering, SKU catalog, LLM gateway token usage | First-class token usage records and SKU rates; invoice line items for inference |
| Per-minute fractional vGPU billing | GPU-hour based | Optional finer-grained usage records or proration for fractional jobs |
| On-demand / short-term / offtake products | SKU catalog + estimate invoices | SKU categories (dedicated, fractional, token, reserved) and documentation for packaging |
| Multi-org, project quotas, reseller RBAC | `GryviaTenant` + namespace quotas + optional tenant RBAC | Pool-level access policies; extend tenant model if needed |
| Unified K8s + KVM/VMs + bare metal | K8s Jobs/StatefulSets/InferenceServices/Workspaces; VM path via Zyvor FluxVM/Kairon | Keep K8s-first; document integration points with VM orchestration |
| White-label admin + user portals, self-service | Dashboard + API gateway with admin/tenant roles | Themeable UI, self-service quota requests, clearer consumption views |
| Recovery after power loss, operations | Checkpoint hooks, elastic training, reservations | Document and harden existing recovery paths |
| Demand network / GPU Mesh wholesale | MultiKueue federation | Out of core scope; possible future capacity marketplace feature |
| Utilization toward 100% via pooling + overcommit | Strong placement + elastic jobs; depends on sharing mode | Pool + controlled overcommit closes most of the gap |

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

- Proprietary GPU hypervisor / full software-defined vGPU stack (Hosted.ai’s differentiator).
- Demand marketplace / GPU Mesh.
- Full white-label multi-product billing system (WHMCS/Stripe depth). Gryvia already has estimate invoices + webhook seam.
- Bare-metal and KVM as first-class products (Gryvia remains K8s-native; integrate with Zyvor VM stack).

## Next steps

1. Review and refine this mapping.
2. Implement `GryviaGpuPool` CRD + controller skeleton (gpu-operator or ai-operator).
3. Wire pool awareness into placement and admission.
4. Add token metering path from LLM gateway → usage records.
5. Update GPU-as-a-Service guides and SKU examples.
6. Validate on kind (CPU stand-ins) then real GPU hardware per `docs/gpu-validation.md`.

This keeps Gryvia’s deterministic, operator-based, open design while closing the practical gaps that matter for multi-tenant GPUaaS utilization and monetization.
