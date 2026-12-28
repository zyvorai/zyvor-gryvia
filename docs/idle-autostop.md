# Idle autostop and reclaim

How Gryvia frees GPU capacity when workspaces, jobs or inference services go idle.

| Surface | Mechanism | Status |
|---|---|---|
| Workspace | `idleTimeoutMinutes` + optional `gryvia.io/idle-action: pause` | Have ([workspaces](workspaces.md)) |
| Inference service | `spec.scaleToZero` + LLM gateway wake | Have ([inference-serving](inference-serving.md)) |
| AI job | `spec.idleTimeout` → phase `Cancelled` | Have (this page) |

## Job `idleTimeout`

The limit is on **GPU idleness**. While the job is `Running`, the ai-operator reads how busy its GPUs were in the
last 5 minutes. When they stay below the idle threshold (10 percent, or `--idle-reclaim-threshold`) for all of
`spec.idleTimeout`, it finishes the job as `Cancelled` with reason `IdleTimeout` and tears down the workload (PVC kept).

Where the measurement comes from:

- `aiOperator.gpuTelemetry.prometheusURL` (flag `--gpu-telemetry-prometheus-url`): `DCGM_FI_DEV_GPU_UTIL` of the job's
  running pods, from a Prometheus that scrapes dcgm-exporter with pod attribution. The busiest GPU counts, and every
  running pod needs samples. With `networkPolicy` or a firewall in between, the operator must be able to reach it.
- Otherwise `status.metrics.gpuUtilization`, only while its `gpuUtilizationTime` is under 5 minutes old.

**Without a measurement nothing is cancelled.** The job shows condition `IdleTimeoutActive=False` with reason
`NoGPUTelemetry` (or `NoGPUs` for a CPU-only job) and the message says what is missing. A gap in the telemetry
restarts the idle clock, as does a pause of the operator. MIG slices do not report `DCGM_FI_DEV_GPU_UTIL`, so MIG jobs
are not judged. This has been tested against a fake Prometheus, not on GPU hardware.

A job shows when it will be cancelled (condition `IdleTimeoutActive`, reason `GPUIdle`). **Keep running** on the job
page, or `POST /api/jobs/{name}/keep-running`, holds the limit off. Opt-in reclaim for all jobs, with a warning and grace
period, is described under [idle-GPU reclaim](kueue-integration.md#idle-gpu-reclaim-opt-in).

To restart the clock by hand:

```bash
kubectl annotate gryviaaijob my-job gryvia.io/last-activity="$(date -u +%Y-%m-%dT%H:%M:%SZ)" --overwrite
```

`gryvia workspace ssh` / `sync` already refresh the annotation on workspaces.
