# Confidential GPU & Attested Workloads

> **Status: partial implementation started.** Types and a basic admission hook are in progress on the `feat/confidential-gpu-admission` branch. Full quote verification, node agent, and hardware testing remain open.

## Goal

Allow a tenant or job to require that it only runs on attested confidential GPUs, and record the attestation result in the job status.

## Current progress

- `GryviaAIJobSpec.Security.RequireConfidential` field added.
- Stub admission path that looks for CC-capable `GryviaGpuNode` objects.
- Status field planned for recording the check result.

## Remaining

- Node agent or DaemonSet that reports confidential computing capability and collects quotes.
- Real attestation verifier integration.
- Hardware validation on Hopper/Blackwell CC devices.
- Scoring preference for CC nodes when the flag is set.

See also [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).
