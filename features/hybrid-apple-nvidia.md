# Hybrid fleets (NVIDIA + Apple Silicon) — design sketch

**Priority 1** from [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).

## Goal

One control plane that can place and bill work on both discrete NVIDIA GPUs and Apple Silicon unified memory (Mac Studios / Mac Minis running MLX or llama.cpp), under the same tenants, quotas and SKUs.

## Minimal viable shape

1. **Node registration**
   - New optional CRD `GryviaAppleNode` (or extend `GryviaGpuNode` with a `runtimeClass` / `memoryType` field).
   - Lightweight agent (DaemonSet or host process) reports unified memory size, available cores, and supported runtimes (`mlx`, `llama.cpp`).

2. **Admission & scoring**
   - AI operator node selection already scores on GPU type, free memory, RDMA, etc.
   - Add a parallel path: if the job requests `runtime: mlx` or `memoryType: unified`, score only Apple nodes; otherwise prefer NVIDIA.
   - Quotas can be expressed in GPU-hours or memory-GiB-hours so both classes count against the same budget.

3. **Job / InferenceService**
   - `GryviaAIJob.spec.runtime` and `GryviaInferenceService.spec.runtime` accept `vllm | mlx | llama.cpp`.
   - Placement writes the chosen node class into status.

4. **Billing**
   - SKU catalog already supports region/tier prices. Add optional `memoryGiBHour` rate for unified-memory SKUs.
   - Usage records carry `memoryType` so reports can split NVIDIA vs Apple spend.

## Non-goals for the first slice

- Full MIG-style partitioning of unified memory.
- Automatic image conversion between CUDA and MLX.
- Cross-node distributed training that mixes the two architectures.

## Next concrete steps

- [ ] Define the CRD delta (or new kind) and regenerate.
- [ ] Stub the agent that creates `GryviaAppleNode` objects.
- [ ] Extend the scoring function with a `memoryType` filter (behind a feature flag).
- [ ] Add one example job YAML and a unit test for the scorer.

This is design only; no runtime changes yet.
