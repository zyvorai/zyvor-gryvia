# Confidential GPU & Attested Workloads

> **Status: control-plane hook implemented (alpha).** Types, node fields, and admission rejection are on the `feat/confidential-gpu-admission` branch. Full quote verification, node agent, CRD regeneration, and hardware testing remain open.

## Goal

Allow a tenant or job to require that it only runs on attested confidential GPUs, and record the attestation result in the job status.

## Current progress

- `GryviaAIJobSpec.Security.RequireConfidential` added.
- `GryviaAIJobStatus.Attestation` added.
- `GryviaGpuNode` Spec/Status `ConfidentialComputing` fields added.
- `checkConfidentialRequirement` lists CC-capable nodes and rejects the job (PhaseRejected) when none exist.
- Attestation status is recorded on the job.
- Wired into `admissionGate` so the check runs even when the main admission gate is disabled.

## Remaining

- Regenerate CRDs and `zz_generated.deepcopy.go`.
- Unit tests for the requireConfidential path.
- Node agent or DaemonSet that reports confidential computing capability and collects quotes.
- Real attestation verifier integration.
- Hardware validation on Hopper/Blackwell CC devices.
- Scoring preference for CC nodes when the flag is set.

See also [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).
