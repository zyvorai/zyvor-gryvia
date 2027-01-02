# Native GPU host bootstrap readiness and inventory publisher

Use this optional whole-NVIDIA-GPU host agent with the existing AWS, Azure
and GCP burst adapters and native GPU probe. It independently measures the
cloud identity, GPU driver, MIG mode, device-plugin readiness and physical
inventory before publishing admission evidence.

## Prepare the node image and control plane

For safety the host agent does **not** install kernel drivers or enroll
arbitrary hosts into Kubernetes. Bake and test a Linux GPU image with a
pinned NVIDIA driver, compatible container toolkit, configured NVIDIA
RuntimeClass, Python 3.11+, the Gryvia capacity sources and a separately
authorized kubelet enrollment mechanism. Configure GPU workload runtime
support as well (the existing Job renderer assumes the cluster's runtime
handles NVIDIA device allocation). Do not pass long-lived cluster
credentials in cloud user data. Use your authenticated provisioning
channel to deliver the protected per-instance configuration after cloud
allocation.

An authorized node administrator must set the opt-in label
`gryvia.io/whole-gpu=true` and the existing exact tenant isolation taint
`gryvia.io/dedicated=<tenant>:NoSchedule` during node join, before arbitrary
workloads can schedule. Keep admission controls preventing direct GPU
access and unauthorized toleration/node-binding use. This agent does not
modify node labels or taints.

Generate the digest-pinned NVIDIA plugin DaemonSet:

```sh
python3 gpu_bootstrap.py --config /etc/gryvia/bootstrap.json plugin-manifest | kubectl apply -f -
```

Run only with authorized cluster administrator credentials. The manifest
targets opted-in nodes, uses the specified NVIDIA RuntimeClass, disables
service account automount, sets whole-GPU mode and mounts the kubelet
device-plugin directory. It assumes the standard upstream NVIDIA plugin
container, standard host driver installation and default kubelet plugin
socket path. Pin the **platform-specific image manifest digest** whose
digest matches the runtime-reported imageID; a multiarch index digest may
not match it. No time slicing, MPS, MIG or custom sharing config is deployed.
Do not install competing device plugins on these nodes. Use cluster-specific
admission options for this system namespace; the hostPath is deliberately
restricted to the device-plugin socket directory.

The actual DaemonSet UID is supplied by the cluster administrator after
creation. Precreate a dedicated inventory ConfigMap in the protected
namespace with name computed by gpu_probe.receipt_name(instance), and
annotation gryvia.io/instance set to the exact Gryvia instance ID. Pin its
actual UID too. The publisher should have only get/patch on that exact
ConfigMap, get on its own Node, and cluster-wide Pod list for readiness;
do not give its credential arbitrary writes to Nodes, workloads or other
inventory objects. Authenticate each host to the provisioning channel.
Metadata alone is not cryptographic remote attestation.

## Host configuration

Example (replace all placeholders with independently provisioned values):

```json
{
  "provider": "aws",
  "scope": "123456789012/eu-west-1",
  "instance": "aws-123456789012-eu-west-1-i-12345678",
  "cloud_uid": "i-12345678",
  "cluster": "gpu-eu",
  "node": "gpu-node-1",
  "node_uid": "actual-node-uid",
  "tenant": "alice",
  "exclusive": true,
  "gpu": {"count": 1, "name": "NVIDIA H100 80GB HBM3", "memory_mib": 80000,
          "driver_version": "570.1.2"},
  "plugin": {
    "namespace": "kube-system",
    "name": "gryvia-nvidia-plugin",
    "uid": "actual-daemonset-uid",
    "image": "registry.example/nvidia-plugin@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "runtime_class": "nvidia"
  },
  "attestation_namespace": "gryvia-inventory",
  "inventory_uid": "actual-configmap-uid",
  "kubernetes": {
    "server": "https://kubernetes.example.internal",
    "ca_file": "/etc/gryvia/cluster-ca.pem",
    "token_file": "/etc/gryvia/bootstrap-token",
    "namespaces": ["gryvia-inventory"],
    "timeout": 5
  },
  "datasets": {}
}
```

For Azure, scope is the adapter's exact subscription/resource-group/location
string; for GCP, project/zone. Both require launch_token (the existing
provision command hash) and actual immutable cloud UID. The worker derives
the Gryvia instance ID using the same adapter hash. AWS uses IMDSv2 only,
matches the account/region and instance ID; standard availability zones
only. Azure and GCP use their fixed link-local metadata endpoints without
proxies or redirects. No cloud credentials or metadata tokens are logged.
UID, node, plugin and inventory provisioning pins remain administrator
authority.

## Reconcile

```sh
python3 gpu_bootstrap.py --config /etc/gryvia/bootstrap.json check
python3 gpu_bootstrap.py --config /etc/gryvia/bootstrap.json publish
```

Check emits the inventory ConfigMap document without mutating the API.
Publish validates the precreated ConfigMap UID, annotation and existing
inventory identity, rejects observation rollback and uses JSON Patch UID
and resourceVersion preconditions to update it. It never creates a new
ConfigMap or adopts a replaced one. Run on a short supervisor timer, e.g.
every 10 seconds, with nonoverlapping executions. All host, node and plugin
checks must fit the 30-second readiness freshness window. Large dataset
file hashes may require a different verified staging strategy.

The agent rejects mismatched driver version, MIG enabled or pending,
duplicate hardware UUIDs, inconsistent physical and device-plugin counts,
wrong tenant taint, nonready nodes, wrong plugin UID/image/runtime, unexpected
plugin command/config, and unverified dataset bytes. A failed check never
refreshes inventory; the last receipt expires. GPUProbe continues to
verify ledger identity, workload isolation and current Node state separately.

To require native bootstrap evidence (rather than legacy trusted collector
receipts), add the following under the GPU probe cluster configuration:

```json
"bootstrap_required": {
  "H100": {
    "driver_version": "570.1.2",
    "plugin_uid": "actual-daemonset-uid",
    "plugin_image": "registry.example/nvidia-plugin@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }
}
```

Each allowed SKU needs its own entry. The provider is checked against the
burst offer. Changing driver or plugin requires controlled reconfiguration
and re-attestation; existing receipts do not silently authorize the new
version. This policy is enforced for inventory admission, not for drain.

## Validation and operational boundaries

Tests simulate metadata, NVIDIA command outputs, device-plugin Pod state,
ConfigMap identity and the strict probe policy. No actual kernel driver,
kubelet registration, NVIDIA runtime, device plugin deployment, GPU or
cloud instance was contacted. Automatic image building, driver installation,
cluster enrollment and actual Spot replacement provisioning remain
separate tasks.
