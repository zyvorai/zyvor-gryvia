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

DRA uses Kubernetes batch Jobs. With native queues disabled, kube-scheduler
selects devices using the full DeviceClass/claim selectors. With native
queues enabled, the optional restricted inventory gate below is required.
External queue integrations, enforced preflight, elastic resizing, pinned
placement and required topology still fail closed.

## Native DRA inventory admission (opt-in)

Configure the native queue ConfigMap's `policy.yaml` with dedicated DRA GPU
driver names. The default empty list disables native DRA.

```yaml
draDrivers:
  - gpu.example.com
queues:
  - name: research
    maxGPU: 16000
    borrow: true
```

For each enabled driver, provision a class using **only** the exact driver
selector, such as:

```yaml
apiVersion: resource.k8s.io/v1
kind: DeviceClass
metadata:
  name: your-gpu-class.example.com
spec:
  selectors:
    - cel:
        expression: 'device.driver == "gpu.example.com"'
```

This is a restricted native planner for exclusive, node-local whole devices.
The administrator must ensure each enabled driver publishes only eligible GPU
devices, never aliases the same hardware across pools/drivers, and does not
advertise those same devices through an extended-resource device plugin.
The class/claim must be trusted and must not change while jobs are admitted.
Gryvia does not evaluate arbitrary CEL, device request constraints, admin
access, capacity sharing, alternative requests, or device tolerations.

The scheduler considers only complete highest-generation ResourceSlice pools,
rejects duplicate devices and unsupported network/shared-counter pools, and
excludes shared, directly tainted, or binding-condition devices. All allocated
ResourceClaims (including claims outside Gryvia and claims being deleted) are
deducted. Active Gryvia jobs retain their declared reservations; confirmed
allocations belonging to their controlled Jobs and Pods are credited against
those reservations, at most once per device. Unknown ownership is never
credited. Fragmented free devices on separate nodes cannot satisfy a single
multi-device pod. Node readiness, cordons, node selectors and node taints
are checked. The queue applies the same ancestor caps, guarantees, weights
and priority policy as extended-resource devices.

Native DRA writes a `NativeDRAPool` reservation condition and revalidates the
template/class before creating a Job. It does not create ResourceClaims itself
or perform actual device allocation. Pending workloads requeue with
`NativeDRAUnsupported`, `NativeDRAInventoryUnavailable`, or
`NativeDRAWaitingForDevices` as applicable. Native preemption and predicted
DRA release times are disabled. Required node affinity, named reservations and
suspended workloads are not supported in native DRA. DRA GPU shape and
backend selection are immutable through the validating webhook.

Both delegated and native DRA Jobs report the last observed allocated device
count and bound nodes in existing status fields, with the `DRAAllocated`
condition describing partial/full allocation or observation failure.
Counts come from owned claims on nonterminal pods, not requested counts or
GPU utilization. The previous observation is retained if reading claims fails.

The Helm role grants read-only access to ResourceSlices, ResourceClaims,
DeviceClasses and ResourceClaimTemplates. Non-Helm installs need equivalent
access. This is an advisory, periodically refreshed view, not an atomic
cross-resource inventory snapshot or a Kubernetes allocation transaction.
DeviceTaintRules, driver health beyond direct slice taints/binding conditions,
arbitrary affinities and all kube-scheduler predicates are not modeled; final
allocation remains with Kubernetes. A pool update or external claim can
invalidate a native estimate, leaving pods waiting. The native gate is
opt-in and not a substitute for the DRA scheduler.

See the Kubernetes [ResourceSlice API](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-slice-v1/)
and [ResourceClaim API](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-v1/)
for the underlying device and claim lifecycle.

No live GPU or DRA-enabled cluster validation has been performed.
