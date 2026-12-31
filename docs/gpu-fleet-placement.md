# Live GPU fleet placement

Fleet placement optionally biases built-in GryviaAIJob placement toward cool,
lower-draw physical NVIDIA nodes with available framebuffer headroom, and
away from observed thermal failures. It never changes the extended-resource
request, GPU capacity, reservation accounting, or Kubernetes device allocation.

## Enable the producer

Set Helm value `gpuOperator.dcgmNamespace` to the **trusted, administrator-only**
namespace hosting the DCGM exporter, or pass `--dcgm-namespace=<namespace>` to
the GPU operator. Keep that namespace inaccessible to untrusted workload
authors: the operator already discovers exporter pods by component label or
name. Node annotation writes must also be restricted to trusted controllers.
The default empty value disables publishing. The normal GPU status path
continues to work regardless.

Every scrape publishes one atomic `gryvia.io/gpu-fleet-observation` annotation
when all devices have unique physical GPU UUIDs and complete temperature,
framebuffer-free and power readings; invalid observations are removed, not
refreshed. The physical device count must equal allocatable whole GPUs. MIG
and advertised sharing configurations are rejected. The annotation includes
resource name, UTC scrape-start time, device count, minimum free MiB across
devices, maximum temperature, maximum and summed instantaneous watts, and
counts of thermal degraded/failed devices. No individual device ID is exposed.

The consumer expires snapshots after two minutes and rejects future or
inconsistent snapshots. A missing metric is unknown, not zero. Check that
the exporter exposes DCGM_FI_DEV_GPU_TEMP, DCGM_FI_DEV_FB_FREE and
DCGM_FI_DEV_POWER_USAGE and that health checks run at least once per minute.
The timestamp is the scrape time, not a guarantee of hardware sample freshness;
the exporter must provide current measurements.

## Enable job preference

Add these annotations to any existing eligible whole-device GryviaAIJob:

```yaml
metadata:
  annotations:
    gryvia.io/fleet-placement: "true"
    gryvia.io/fleet-min-free-memory-mib: "32000"
    gryvia.io/fleet-max-temperature-c: "80"
    gryvia.io/fleet-max-power-w: "250"
```

All thresholds are optional and **soft**: min framebuffer headroom defaults
to no threshold, maximum temperature to 80 C, and max instantaneous watts per
GPU to no threshold. The score penalizes threshold violations and measured
thermal degradation/failure, and modestly favors cool, lower-draw nodes.
Unobserved/stale nodes receive zero adjustment. Existing capacity, topology,
dataset locality, fabric and carbon logic still applies. Gryvia translates its
selection into preferred node affinity (or existing explicit pinning, if
requested); actual allocation remains with the Kubernetes device plugin.
Telemetry can change after placement. A minimum across all devices is
conservative, not a promise that any specific device has been reserved.

Supported: built-in whole NVIDIA GPU placement. Unsupported: DRA, MIG,
fractional/time-sharing job requests, compact/fragmentation strategies, and
Kueue/KAI/Volcano placement. No new eviction, power cap, or energy prediction
is performed. For remediation, evaluate the existing GPU health and
PDB-respecting remediation controllers separately; a thermal observation is
not predictive hardware failure evidence.

## Operations

Inspect the snapshot using `kubectl get node <node> -o json` and look under
metadata.annotations. Compare the timestamp and device count against DCGM
and allocatable resources before relying on the preference. Disable a job's
preference by removing all four fleet annotations. Disable publication by
clearing the trusted exporter namespace; old snapshots expire automatically.
