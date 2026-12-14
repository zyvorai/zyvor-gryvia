# Next Features for Gryvia (ranked)

**Status: design + skeleton types on `feat/confidential-gpu-admission`.** Gryvia is alpha (`gryvia.io/v1alpha1`). Hardware verification, Kueue/KAI GPU runs, and real vLLM/Triton workloads remain the highest-leverage open work (see [ROADMAP.md](../website/docs/guides/ROADMAP.md)).

This ranked list focuses on features that differentiate a multi-tenant GPU platform once the core placement, metering, and ML controllers are proven on real hardware. Each item includes why it matters, a minimal viable shape, and how it builds on existing CRDs/operators.

## Priority 1 — Hybrid fleets (NVIDIA + Apple Silicon)

**Why:** Teams already mix DGX/HGX nodes with Mac Studios / Mac Minis (MLX, llama.cpp, local fine-tunes). A single control plane that admits against both discrete GPU memory and unified memory, with the same tenants/quotas/billing, removes a second scheduler.

**Shape:**
- Optional `GryviaAppleNode` (or extend `GryviaGpuNode`) registered by a lightweight agent (reuse ideas from zyvor-gryvia-apple).
- Admission scores unified-memory reservations the same way it scores `nvidia.com/gpu` and MIG slices.
- `GryviaAIJob` / `GryviaInferenceService` can request `runtime: mlx | llama.cpp | vllm` and get placed on the matching node class.
- Shared billing: GPU-hour or memory-hour SKUs that cover both.

**Status:** Skeleton types (`HybridFleetConfig`) added. See `features/hybrid-apple-nvidia.md`.

**Builds on:** existing node selection scoring, tenants, quotas, metering.

## Priority 2 — Confidential GPU & attested jobs

**Why:** Regulated workloads (pharma, finance, government) need GPU confidential computing (NVIDIA CC / TEE) plus attestation before a job is allowed to run.

**Shape:**
- Node labels / `GryviaGpuNode` status for CC-capable devices.
- Optional admission policy: `requireAttestation: true` on a `GryviaAIJob` or tenant.
- Integration point for a quote/attestation verifier (operator or webhook).
- Job status records the attestation result.

**Status:** Control-plane hook implemented. Admission rejects jobs that require confidential GPUs when no CC-capable node is registered. Full quote verification remains open. See `features/confidential-gpu.md`.

**Builds on:** admission webhook, GPU node registration.

## Priority 3 — Production inference serving (vLLM / TensorRT-LLM / Triton)

**Why:** The `GryviaInferenceService` controller exists, but real continuous-batching, prefix caching, speculative decoding, and Gateway API + HPA behavior are unverified.

**Shape:**
- First-class templates / examples for vLLM with continuous batching, chunked prefill, and KV-cache metrics exported to the existing Flight Recorder / fabric signals.
- Intent routing in the LLM gateway: route by model, max-tokens, or latency SLO; overflow to external provider when local capacity is exhausted (already sketched).
- Canary + SLO gating that actually consumes vLLM Prometheus metrics.

**Status:** Skeleton types (`InferenceServingConfig`) added. See `features/production-inference.md`.

**Builds on:** inference service controller, LLM gateway, observability.

## Priority 4 — Dynamic DAGs & richer workflows

**Why:** `GryviaWorkflow` already supports `dependsOn`, conditions, retries, and cron. Fan-out, dynamic generation from step outputs, and richer retry strategies are still design sketches in `features/`.

**Shape:**
- Implement `forEach` / fan-out with bounded parallelism.
- Allow a step to emit a list of child jobs (dynamic DAG).
- CLI: `gryvia workflow status|graph|logs|retry`.
- Export to Argo (optional).

**Status:** Skeleton types (`DynamicDAGConfig`) added. See `features/dynamic-dags.md`.

**Builds on:** existing ML controllers and workflow CRD.

## Priority 5 — Carbon-aware & cost-aware placement

**Why:** GPU-hours are expensive and energy-intensive. Preferring nodes with lower carbon intensity or lower spot price (when available) improves FinOps without changing the core scheduler.

**Shape:**
- Optional node annotations or external signal (carbon intensity API, electricity price).
- Scoring bonus in the existing node selection logic (same place as RDMA/NVLink scores).
- Recommend-only mode first (status field `preferredForCarbon`).

**Status:** Skeleton types (`CarbonAwareConfig`) added. See `features/carbon-aware.md`.

**Builds on:** AI operator scoring, billing/SKU catalog.

## Priority 6 — Stronger isolation for multi-tenancy

**Why:** Time-slicing and MIG give compute isolation, but memory and side-channel isolation for untrusted tenants is still weak.

**Shape:**
- Optional `isolation: kata | gvisor | nvidia-cc` on jobs or tenants.
- GPU memory optimizer already exists; extend it with hard limits and eviction signals.
- NetworkPolicy templates per tenant (already partially present).

**Status:** Skeleton types (`IsolationConfig`) added. See `features/isolation.md`.

**Builds on:** GPU sharing policy, tenant controller, admission.

## Priority 7 — Predictive reclaim & right-sizing

**Why:** Idle workspaces and inference services already scale-to-zero. Extending that to training jobs (with checkpoint safety) and recommending smaller GPU types from historical utilization reduces waste.

**Shape:**
- Idle detection via DCGM / eBPF metrics → recommend or auto-evict after a grace period (opt-in).
- Right-size suggestions written to job status or a `GryviaCostPredictor` enhancement.

**Status:** Skeleton types (`RightSizeConfig`) added. See `features/predictive-reclaim.md`.

**Builds on:** checkpoint guard, cost predictor, usage records.

## How to use this list

1. Pick one Priority 1–3 item and write a short design doc under `features/` (same style as existing files).
2. Open an issue linking the design.
3. Implement behind a feature flag / opt-in controller so the alpha surface stays stable.
4. Verify on real GPU hardware before claiming the feature in the README.

All skeletons above are already on the `feat/confidential-gpu-admission` branch so they can land in a single PR.

See also the current planned waves in the [ROADMAP](../website/docs/guides/ROADMAP.md).
