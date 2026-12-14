# Confidential GPU & Attested Workloads

> **Status: design.** Not implemented. Targets NVIDIA Confidential Computing (Hopper/Blackwell) and similar TEEs.

## Goal

Allow a tenant or job to require that it only runs on attested confidential GPUs, and record the attestation result in the job status.

## Node side

- `GryviaGpuNode` status (or labels) report `confidentialComputing: true` and the device mode.
- Optional node agent or DaemonSet collects the quote / attestation evidence.

## Admission

Existing validating admission webhook is extended (opt-in):

```yaml
spec:
  security:
    requireConfidential: true
    # optional: minAttestationLevel, allowedVendors, ...
```

If the selected node cannot prove attestation, the job stays Pending with a clear reason.

## Status

```yaml
status:
  attestation:
    verified: true
    timestamp: "2026-12-14T..."
    quoteHash: "..."
```

## Implementation notes

- Start with a webhook or external verifier; do not block the core scheduler.
- Document the threat model: what is protected (model weights in GPU memory, intermediate activations) vs what is not.
- Pair with the existing GPU memory optimizer and tenant NetworkPolicies.

## Why it belongs in Gryvia

Multi-tenant GPU-as-a-Service platforms are increasingly asked for confidential computing. Putting the policy next to the existing admission and billing path keeps the experience consistent.

See also [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).
