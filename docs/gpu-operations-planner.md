# GPU operations planner

The standard-library module `services/api-gateway/gpu_operations_planner.py` provides offline planning primitives. These are not yet registered as gateway routes or connected to controllers.

Run unit tests:
    
    cd services/api-gateway
    python -m unittest test_gpu_operations_planner

Functions: inventory (Kubernetes allocatable resources); doctor (health triage); placement (verified-isolation-aware candidate selection); route (tenant-scoped prefix-aware worker selection); energy (sample integration); quote (decimal estimate); recovery (verified checkpoint selection); attestation (external verifier evidence gate); fabric (observed link qualification); simulate (static packing).

Inputs must be trusted, current observations from authenticated collectors. In particular, the attestation function is not a verifier and cannot establish trust in caller-supplied booleans. Prefix routing is not a KV transport. Placement is not runtime enforcement. Quotes are not invoices. No function mutates cluster state. Actual DRA, GPU sharing, MPS, MIG orchestration, NIXL transfer, power control, cloud provisioning and security verification remain separate integration work.
