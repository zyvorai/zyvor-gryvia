# Hybrid Fleets (NVIDIA + Apple Silicon)

**Status: skeleton types added.**

## Goal

Single control plane that can place jobs on both discrete NVIDIA GPUs and Apple Silicon unified-memory nodes.

## Skeleton

- `HybridFleetConfig` (PreferredRuntime, AllowAppleSilicon) defined in `next_features_types.go`.
- Next: extend node registration, scoring, and billing SKUs.

See also [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).
