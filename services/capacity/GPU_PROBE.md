# Native Kubernetes GPU inventory and safe drain

The AWS, Azure and GCP capacity adapters can invoke the shipped
`gpu_probe.py` executable rather than an external integration. It is opt-in,
uses the shared capacity SQLite database, TLS-verified Kubernetes REST API,
and administrator-published host evidence. A running VM or a device-plugin
resource alone does not make a pool schedulable.

Configure the provider adapter's probe_argv as:

```json
["python3", "/opt/gryvia/services/capacity/gpu_probe.py", "--db",
 "/var/lib/gryvia/capacity.sqlite3", "--config", "/etc/gryvia/gpu-probe.json"]
```

Example probe configuration (use actual cluster and exact nvidia-smi model names):

```json
{
  "clusters": {
    "gpu-eu": {
      "cluster": "gpu-eu",
      "attestation_namespace": "gryvia-inventory",
      "kubernetes": {
        "server": "https://kubernetes.example.internal",
        "ca_file": "/etc/gryvia/cluster-ca.pem",
        "token_file": "/etc/gryvia/probe-token",
        "namespaces": ["gryvia-inventory"],
        "timeout": 5
      },
      "gpu_names": {"H100": "NVIDIA H100 80GB HBM3"},
      "system_daemonsets": ["kube-system/nvidia-device-plugin"],
      "cordon_on_drain": false
    }
  }
}
```

The probe gets Nodes, lists Pods across all namespaces (with pagination), and
gets inventory ConfigMaps in the protected namespace. Grant node patch only
when cordon_on_drain is explicitly enabled. The Job executor additionally
needs node get access for cloud-bound jobs. Apply dedicated node taint
`gryvia.io/dedicated=<tenant>:NoSchedule` (tenant must be a valid Kubernetes
label value). Admission controls must restrict node binding, tolerations,
privileged Pods, scheduler identities and direct access to GPUs. Only approved
non-GPU DaemonSets and known ledger-managed Job UIDs may occupy a ready node.
DaemonSet allowlisting is administrative trust, not UID attestation.

## Host inventory

On an independently authenticated, trusted provisioned host with NVIDIA drivers,
run Python 3.11+ and the fixed /usr/bin/nvidia-smi executable. The collector
queries physical GPU UUID, model, and memory in MiB; it checks optional
dataset files against SHA-256 and timestamps the observation. Example
root-owned configuration (fill in actual observed identity from trusted
provisioning and cloud metadata, not from a tenant or the probe command):

```json
{
  "attestation_namespace": "gryvia-inventory",
  "identity": {
    "instance": "aws-instance-example",
    "pool": "aws-instance-example",
    "cluster": "gpu-eu",
    "tenant": "alice",
    "node": "gpu-node-1",
    "node_uid": "actual-kubernetes-node-uid",
    "provider_id": "aws:///eu-west-1a/i-example",
    "cloud_uid": "i-example",
    "exclusive": true
  },
  "datasets": {}
}
```

Publish via a separately authorized inventory publisher on a trusted host:

```sh
set -o pipefail
python3 gpu_inventory.py --config /etc/gryvia/host-inventory.json --configmap | kubectl apply -f -
```

Repeat frequently enough for inventory to remain at most 30 seconds old,
including probe and adapter processing time. Use a distinct publisher
credential scoped to the inventory namespace, not an ordinary workload or
kubelet credential. Host identity and exclusive use must be independently
established by provisioning; this is not a remote attestation or cloud
metadata verification agent. Dataset hashes establish only the bytes of
configured regular files, not an entire dataset represented by a manifest.
The current implementation expects trusted immutable dataset paths during
collection. Keep host configuration, drivers, publisher and cluster
credential outside tenant control.

## Verification and lifecycle

* Match ledger intent, offer, expected pool and provider-specific Node
  providerID (standard AWS availability zones, Azure VM resource IDs, GCP
  project/zone/name) and separately supplied immutable cloud UID.
* Require fresh host evidence, a Ready and schedulable Node, tenant taint,
  exact nvidia.com/gpu capacity and allocatable counts, no advertised MIG,
  distinct physical UUIDs, exact configured model, sufficient memory, and
  catalog dataset evidence. Whole-GPU mode only; operator must disable
  time slicing, MPS and other oversubscription.
* Atomically publish pool and immutable node name, UID and provider
  identity. Readiness replays and periodic scans cannot change the mapping.
  The executor verifies live node identity and readiness before new Job
  creation, adds the dedicated tenant toleration, and rejects missing
  tolerations during Job reconciliation. Admission restrictions are still
  required to close scheduling races.
* For registered pools, drain checks the pinned identity, optionally
  cordons with UID/resourceVersion JSON Patch preconditions, and confirms
  all ledger bindings finished and no nonallowlisted active Pods. Drain
  uses identity even if receipt is stale, never treats missing nodes or
  evidence as proof of evacuation, and does not perform checkpointing.
  Unregistered/partial allocations require external drain attestation.
  Cloud deletion remains gated by the existing ledger termination checks.

Legacy manually mapped pools continue to work with existing external probes;
the native probe is not an automatic migration or adoption mechanism. No
node driver installation, Kubernetes bootstrap, signed hardware attestation,
checkpoint creation or restoration, GCP/Azure interruption subscription or
live cloud/GPU validation is included. Tests use simulated Kubernetes and
host inventory.

For native metadata and driver/device-plugin verification plus preconditioned inventory publishing, see [GPU bootstrap](GPU_BOOTSTRAP.md).
