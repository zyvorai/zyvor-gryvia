# Multi-vendor accelerator allocation

GryviaAIJob supports explicit whole-device allocations from installed
Kubernetes device plugins. Omit the annotation for the legacy NVIDIA path.

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaAIJob
metadata:
  name: rocm-training
  annotations:
    gryvia.io/accelerator-resource: amd.com/gpu
spec:
  type: training
  image: your-registry/rocm-training:latest
  gpus: 2
```

Supported exact resource names:

| Resource | Device-plugin pool |
|---|---|
| `nvidia.com/gpu` | NVIDIA whole GPUs |
| `amd.com/gpu` | AMD GPUs advertised under this name |
| `gpu.intel.com/i915` | Intel i915 device plugin |
| `gpu.intel.com/xe` | Intel Xe device plugin |

The administrator must install the matching device plugin, drivers and runtime,
and the workload author must choose a compatible image/framework. These names
are exact contracts, not automatic vendor or model selection. Set
`distributed.gpusPerNode` explicitly for distributed jobs; use node selectors
or the existing GPU type label if a specific model is required.

Explicit whole-device requests cannot be mixed with fractional shares, MIG,
DRA or separately declared accelerator resource requests/limits. The webhook
makes the backend annotations immutable (submit a new job to switch backends).
The operator writes matching extended resource requests and limits. Placement
uses bound nonterminal pods and exact resource availability, including
device-specific in-memory placement holds. Kueue users must configure their
own resource flavors and quota. KAI and Volcano are not supported for this
explicit backend.

With the native queue enabled, each device resource has its own capacity pool;
MIG profiles are distinct pools as well. Queue guarantees, ceilings, borrowing
and fair share still count all declared milli-GPUs across devices. Priority
preemption cannot reclaim a different device resource. Predictive release
forecasts account only matching devices as physical capacity, while releases
from other pools may affect shared quota. Global queue ordering remains
conservative across vendors. Native capacity is still advisory aggregate
allocatable minus Gryvia reservations; node placement checks other bound pods.
Legacy fractional GPU accounting is unchanged, and no device-plugin sharing
or utilization isolation is implemented by this change.

## Kubernetes Dynamic Resource Allocation (DRA)

For Kubernetes exposing `resource.k8s.io/v1` with DRA enabled, an administrator
installs a compatible DRA driver, configures a DeviceClass and provisions a
ResourceClaimTemplate in the job's namespace. Example (replace the class with
one installed by your GPU driver):

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: accelerator-pair
spec:
  spec:
    devices:
      requests:
        - name: gpu
          exactly:
            deviceClassName: your-gpu-class.example.com
            allocationMode: ExactCount
            count: 2
---
apiVersion: gryvia.io/v1alpha1
kind: GryviaAIJob
metadata:
  name: dra-training
  annotations:
    gryvia.io/dra-claim-template: accelerator-pair
spec:
  type: training
  workloadKind: job
  image: your-registry/gpu-training:latest
  gpus: 2
```

Gryvia verifies one exact device request with the declared per-pod count,
then attaches the template reference to each pod and its trainer container.
It does not request an extended-resource GPU simultaneously. Kubernetes
creates per-pod ResourceClaims and the DRA driver allocates devices;
Gryvia does not impersonate the driver, create DeviceClasses or reserve
ResourceSlices. The Helm role grants read-only template access; non-Helm
installations need `get` on `resourceclaimtemplates.resource.k8s.io`.

DRA is deliberately restricted to built-in kube-scheduler batch Jobs. Native
queue admission, external queue integrations, enforced preflight, elastic
resizing, pinned placement and required topology are not yet supported with
DRA. These combinations fail closed rather than bypassing queue quotas.
No fractional DRA capacity or driver-specific selectors are inferred; the
administrator's DeviceClass determines what counts as a device. Native DRA
inventory/claims accounting is a separate future enhancement.

The implementation is not yet validated on NVIDIA, AMD, Intel or a live
DRA-enabled cluster.
