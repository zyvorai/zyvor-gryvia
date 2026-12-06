# Hardware certification and remaining roadmap

Run on a dedicated GPU cluster with a working device plugin and an existing isolated namespace:

    GPU_LAB_CONTEXT=lab GPU_LAB_NAMESPACE=gpu-lab bash scripts/gpu-lab/run.sh

`GPU_LAB_MODE` (default `cuda`) selects the probe `scripts/gpu-lab/<mode>_probe.py`, which `run.sh` ships in a ConfigMap and runs as a Job (`backoffLimit: 0`, no service-account token, all capabilities dropped). It deletes the Job and ConfigMap when it finishes and writes `<mode>-probe.log`, `job.json` and `pods.json` to `GPU_LAB_OUTPUT` (default `gpu-lab-results`). Other variables: `GPU_COUNT` (default 1, at most 64), `GPU_RESOURCE` (`nvidia.com/gpu`, or an already provisioned `nvidia.com/mig-*` resource), `GPU_IMAGE` (default a PyTorch CUDA image) and `GPU_LAB_TIMEOUT` seconds (default 900). Invalid values exit 2.

| Mode | What it does | Constraints |
|---|---|---|
| `cuda` | Fails when CUDA is absent; checks a matrix multiplication and an exact VRAM readback on every visible device, and records bounded compute throughput (`--seconds`, default 10). | `GPU_COUNT` is the minimum number of visible GPUs |
| `nccl` | Runs under `torchrun`: an NCCL all-reduce checked for exact results before and after a benchmark of 20 iterations of 16 MiB, reporting algorithm and bus bandwidth. | Needs `GPU_COUNT` of at least 2 and `GPU_RESOURCE=nvidia.com/gpu`; one pod, so it measures the GPUs of one node |
| `transfer` | Pinned host-to-device and device-to-host copies (64 MiB, 10 iterations by default) with an exact data check, per GPU. | `GPU_COUNT` is the minimum number of GPUs |
| `power` | Read-only `nvidia-smi` samples (power draw and limit, temperature, memory, utilization; 3 samples 2 s apart) and the energy integrated between samples. | `GPU_RESOURCE=nvidia.com/gpu`; needs `nvidia-smi` in the container |
| `diagnostics` | Read-only `nvidia-smi` inventory, topology, PCIe, ECC and NVLink output; each check is reported as `observed`, `unavailable`, `failed` or `timeout`. Exits 1 unless inventory, topology and PCIe were observed. | Needs `nvidia-smi` in the container. The probe has a `--dcgm` flag (DCGM level-one diagnostics); `run.sh` does not pass it |

`scripts/gpu-lab/dra.sh` is separate: with `GPU_DRA_CLASS` naming an existing NVIDIA `DeviceClass` it creates a `ResourceClaim` for one device and a pod that uses it, runs the CUDA probe, and fails unless the claim records an allocation. It installs and changes no driver.

None of this configures MIG, certifies isolation or validates GryviaAIJob placement, and the NCCL result is one node's all-reduce, not a multi-node fabric benchmark. Run the existing scripts/validate-gpu.sh as well. Without GPUs the probes fail: they have only been run against a fake `kubectl` (`python3 scripts/gpu-lab/test_lab.py`).

The manual `Physical GPU lab` GitHub Actions workflow (modes `cuda`, `nccl`, `power`, `dra`, `transfer`, `diagnostics`; it runs `dra.sh` for `dra`, which needs `gpu_count` 1, and `run.sh` for the rest) requires a dedicated self-hosted runner labelled gryvia-gpu-lab with kubectl, python3 and restricted test-cluster credentials. Never attach production credentials. Review the branch before dispatch. Hardware results must be attached before claiming certification.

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
