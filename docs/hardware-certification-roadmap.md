# Hardware certification and remaining roadmap

Run on a dedicated GPU cluster with a working device plugin and an existing isolated namespace:

    GPU_LAB_CONTEXT=lab GPU_LAB_NAMESPACE=gpu-lab bash scripts/gpu-lab/run.sh

The probe fails when CUDA is absent, checks matrix multiplication and exact VRAM readback, and records bounded compute throughput. Use GPU_COUNT for multiple visible devices and GPU_RESOURCE for an already provisioned MIG resource. This does not configure MIG, certify isolation, measure interconnect bandwidth, or validate GryviaAIJob placement. Run the existing scripts/validate-gpu.sh as well.

The manual GitHub Actions workflow requires a dedicated self-hosted runner labelled gryvia-gpu-lab with kubectl, python3 and restricted test-cluster credentials. Never attach production credentials. Review the branch before dispatch. Hardware results must be attached before claiming certification.

## Remaining implementation gates

| Area | Required evidence before completion |
|---|---|
| Runtime GPU sharing | Concurrent jobs demonstrate enforceable memory limits and isolation; unsupported devices reject requests |
| DRA and accelerators | ResourceClaims allocate and release real NVIDIA/AMD/Intel devices; vendor-specific telemetry verified |
| MIG and MPS | Safe draining, partition changes, rollback and concurrent isolation verified |
| Distributed inference | Prefill/decode routing, cache transfer, failure recovery, TTFT and token throughput measured |
| Fabric | NCCL, NVLink, PCIe and RDMA benchmark results with topology-aware placement |
| Power | Per-job energy accounting and bounded power control with administrator approval |
| Distributed training | Multi-node training, checkpoint recovery and straggler handling |
| Commercial cloud | Provisioning lifecycle, idempotent billing, tenant isolation and payment reconciliation |
| Security | GPU attestation where supported, signed artifacts, memory isolation and threat model |
| Autopilot | Dry-run recommendations, explicit approvals, rollback and measured improvements |

Do not represent these gates as implemented by this PR. No GPU hardware has been used to test this change yet.
