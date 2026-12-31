# Guarded GPU maintenance windows

An opt-in maintenance path in the GPU health controller coordinates operator-
authorized, bounded maintenance. It uses the existing GPU remediation
capability (`platformCompletion.gpuHealth=true` and
`platformCompletion.gpuRemediation=true`) and Kubernetes eviction API. Existing
health checks without the maintenance annotation retain their prior behavior.

## Policy

Set the annotation `gryvia.io/maintenance-policy` on an administrator-owned
`GryviaHealthCheck`. Restrict write access to this resource to infrastructure
operators. The annotation contains strict JSON:

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaHealthCheck
metadata:
  name: gpu-maintenance
  annotations:
    gryvia.io/maintenance-policy: |
      {
        "mode": "scheduled",
        "start": "2027-01-02T02:00:00Z",
        "end": "2027-01-02T04:00:00Z",
        "nodes": [{"name": "gpu-source", "uid": "REPLACE-SOURCE-NODE-UID"}],
        "checkpointMaxAgeSeconds": 300,
        "maxLostSteps": 2,
        "checkpoints": [{
          "jobUID": "REPLACE-AIJOB-UID",
          "step": 1000,
          "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "verifiedAt": "2027-01-02T02:00:30Z",
          "destination": {"name": "gpu-target", "uid": "REPLACE-TARGET-NODE-UID"}
        }]
      }
spec:
  target:
    type: node
    selector:
      maintenance-pool: gpu
  onFailure:
    drain: true
```

Replace all IDs, timestamp, step, selector and digest with real values.
Timestamp windows are UTC/RFC3339, half-open, maximum 24 hours. A policy
explicitly names one to four source node UIDs within the selector. The
`scheduled` mode acts within the window regardless of health checks;
`failure` mode additionally requires a measured failed health check. At
most one checkpoint-approved GPU job is supported per policy. CPU-only
maintenance may omit the checkpoints list. Unknown policy fields, invalid
windows, duplicate nodes and reset/reboot combinations fail closed.

## Gates and behavior

1. Read the current reservation inventory from the API server. Protect any
   node listed in reservation allocatedNodes or with reservation labels or
   taints, including the proposed destination. If the inventory cannot be
   read, stop. Future unassigned reservations are not reserved capacity.
2. Preflight **all** nonterminal source pods. Mirror pods and DaemonSets are
   not evicted. Unmanaged pods, DRA, local ephemeral data, lack of opt-in,
   overlapping workers or unsupported GPU job configurations block the source
   before cordon. CPU workloads require the pod annotation
   `gryvia.io/allow-maintenance-eviction: "true"`.
3. A GPU workload must be a single-worker whole NVIDIA GPU GryviaAIJob
   with valid owner UID chain, persistent storage, AIJob opt-in annotation
   `gryvia.io/allow-maintenance-eviction: "true"`, a recent checkpoint guard
   report and a matching administrator-approved checkpoint step/digest.
   All its PVCs must be bound RWX and backed by nonlocal PVs without node
   affinity. Distributed jobs, MIG/shared GPUs, DRA and named reservations
   are deliberately unsupported in this automatic path.
4. The explicit destination must still be Ready, uncordoned, unreserved,
   free of scheduling taints, match the pod's simple node selector, and have
   enough unrequested whole GPU units. Required affinity/spread constraints
   are rejected rather than approximated. The destination screen includes
   bound Pending and terminating pods and conservatively sums init GPU
   requests. It is **not** a scheduler reservation, nor does it pin the
   replacement pod or prove CPU, memory, storage performance, queue or
   topology feasibility. Operators must separately verify these properties.
5. Cordon using an optimistic resourceVersion write and a dedicated
   maintenance-owner annotation. Revalidate before eviction on a later
   reconciliation. At most one eviction is requested per reconcile, with
   UID/resourceVersion preconditions and PDB enforcement. No force deletion.
   A durable source-node GPU eviction claim prevents automatic replay on
   PDB denial, an ambiguous failure or a replacement scheduled back onto
   the same source. Review the claim manually before retrying.
6. Re-read policy authorization, node identity and reservation claims;
   re-run preflight after claiming a GPU eviction. Cross-object checks cannot
   be atomic with Kubernetes scheduling or reservation reconciliation.
   This does not guarantee that a reservation cannot appear in the final
   interval before eviction. Do not race maintenance with reservation
   administration, and independently reserve replacement capacity.

The checkpoint SHA256 in the policy is an **administrator attestation**,
not a byte-level verification performed by the GPU operator. Verify the
checkpoint and test restoreability first, for example with the generation-
fenced protocol where appropriate. Trainer-reported checkpoint timestamps and
steps alone do not prove integrity or durable storage. Confirm the job's
resume hook, storage and restart behavior before enabling disruption.

## Status and cleanup

Inspect `status.conditions[type=MaintenanceReady]` and remediationHistory.
Conditions include Disabled, WaitingForWindow, WindowClosed, Blocked,
WaitingForTermination, Cordoned, EvictionRequested and NoEligiblePods.
NoEligiblePods means the applicable sources have no nonterminal eligible
pods, excluding DaemonSets/mirror pods; it does not prove all GPU processes
have stopped. The controller never resets/reboots, releases reservation
claims, or automatically uncordons a maintenance source. The window stops new
mutations at expiration but does not reverse an already issued eviction.

After maintenance, inspect hardware and workloads, confirm no ambiguous
eviction remains, then explicitly remove
`gryvia.io/maintenance-owner` and `gryvia.io/maintenance-eviction-pod`
from the node and manually uncordon it. Remove or expire the policy first.
Existing health remediation refuses to adopt a maintenance-owned node.

## Tests

Controller tests cover policy validation, reservation and window protection,
all-pod preflight, cordon ownership, PDB refusal, checkpoint freshness and
conservative GPU accounting. Run:
```sh
cd operators/gpu-operator
go test ./controllers -run Maintenance
```
A Kubernetes cluster with real RWX storage, reservation controller, PDBs,
GPU workloads and checkpoint verifier is required for integration validation.
