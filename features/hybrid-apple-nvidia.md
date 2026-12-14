# Hybrid NVIDIA + Apple Silicon Scheduling

> **Status: design.** Not implemented. Relies on the separate [zyvor-gryvia-apple](https://github.com/zyvorai/zyvor-gryvia-apple) agent ideas and the existing Gryvia node selection + tenant model.

## Goal

One control plane, one set of tenants/quotas/billing, that can place:

- CUDA training / vLLM inference on NVIDIA GPUs (full, fractional, MIG)
- MLX fine-tunes, llama.cpp, or local inference on Apple Silicon unified memory

## Admission model

| Resource | NVIDIA path | Apple path |
|----------|-------------|------------|
| Compute  | `nvidia.com/gpu` or MIG profile | GPU cores / Neural Engine (reported by agent) |
| Memory   | GPU memory (DCGM) | Unified memory reservation (existing Apple design) |
| Placement| Existing scoring (GPU type, RDMA, NVLink, free capacity) | Score on free unified memory + thermal/idle state |

A job declares `spec.runtime: vllm | mlx | llama.cpp | pytorch`. The scheduler filters nodes by runtime capability.

## Minimal CRD sketch

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaAIJob
metadata:
  name: mlx-finetune
spec:
  runtime: mlx
  resources:
    memoryGiB: 24          # unified memory reservation
    gpuCores: 8            # optional
  image: ...               # or agent-local model path
  command: ["python", "train_mlx.py"]
```

## Agent

Reuse the lightweight Swift/Python agent pattern from Gryvia for Apple: it heartbeats node status (memory free, GPU utilization, owner present, thermal) into a `GryviaGpuNode` or a new kind. No need to run full Kubernetes on the Mac for the first version; the agent can be a worker that the control plane talks to directly (same model as the Apple repo).

## Billing

SKU catalog already exists. Add memory-hour or core-hour prices so Apple and NVIDIA consumption land in the same `GryviaUsageRecord` / invoice path.

## Open questions

- Do Macs join the Kubernetes cluster (kind/k3s node) or stay external workers?
- How to handle model weight transfer (shared PVC vs agent-local cache)?
- Owner-awareness / yield-and-resume for desktop Macs (already designed in the Apple repo).

See also [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).
