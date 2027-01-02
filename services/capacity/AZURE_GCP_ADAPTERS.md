# Native Azure and GCP GPU adapters

The optional cloud_adapters.py executable implements Azure Resource Manager
and Google Compute Engine REST lifecycle calls with provider credential
libraries, durable one-shot submission claims and independent cluster
readiness/drain evidence. It complements the EC2 adapter, not replaces it.

Install azure-identity for Azure, and google-auth with its requests transport
for GCP, according to your approved dependency policy. The fixed HTTPS
origins use system TLS trust, disallow redirects and HTTP proxies, and bound
response sizes and request timeouts. Credentials are obtained via Azure
DefaultAzureCredential or Google Application Default Credentials. Never
place tokens or service-account private keys in the config or journal.

## Operator configuration

Example protected configuration, with **illustrative placeholders** for all
cloud IDs, sizes, keys and rates. Validate actual SKU availability and
accelerator memory/count before adding an offer to the Gryvia catalog.

```json
{
  "routes": [
    {
      "provider": "azure",
      "region": "us",
      "cluster": "azure-cluster",
      "subscription": "12345678-1234-1234-1234-123456789012",
      "resource_group": "gpu-rg",
      "location": "eastus",
      "probe_argv": ["/opt/gryvia/bin/cluster-probe"],
      "offers": {
        "azure-t4": {
          "sku": "T4",
          "count": 2,
          "memory": 16000,
          "max_rate": 100,
          "spot": false,
          "vm_size": "REPLACE_WITH_VALID_AZURE_GPU_SIZE",
          "image_id": "/subscriptions/12345678-1234-1234-1234-123456789012/resourceGroups/gpu-rg/providers/Microsoft.Compute/images/gpu",
          "nic_id": "/subscriptions/12345678-1234-1234-1234-123456789012/resourceGroups/gpu-rg/providers/Microsoft.Network/networkInterfaces/dedicated-nic",
          "admin_user": "gryvia",
          "ssh_public_key": "ssh-ed25519 REPLACE_WITH_APPROVED_PUBLIC_KEY"
        }
      }
    },
    {
      "provider": "gcp",
      "region": "us",
      "cluster": "gcp-cluster",
      "project": "gpu-project",
      "zone": "us-central1-a",
      "probe_argv": ["/opt/gryvia/bin/cluster-probe"],
      "offers": {
        "gcp-t4": {
          "sku": "T4",
          "count": 2,
          "memory": 16000,
          "max_rate": 100,
          "spot": true,
          "machine_type": "n1-standard-8",
          "accelerator_type": "nvidia-tesla-t4",
          "image": "projects/gpu-project/global/images/gpu-image",
          "subnetwork": "projects/gpu-project/regions/us-central1/subnetworks/private"
        }
      }
    }
  ]
}
```

Each provider/ledger-region/offer tuple must match exactly one route.
Multiple regions/accounts are supported through separate pinned route
entries. The same protected journal must be shared across invocations,
including all routes. A changed scope/config after a command was claimed
is rejected. Do not delete/reset the journal to retry unknown outcomes.

Azure uses a pre-created, dedicated, unattached NIC with no public IP,
an approved managed image, password-disabled Linux SSH access, and one
VM per intent. Use separate NICs per concurrent offer; ensure catalog
capacity does not assume multiple VMs can share the same NIC. The network
interface remains after VM deletion. The OS disk is requested to delete.
Azure Spot uses Delete eviction and a positive explicit spot_max_price
in USD/VM-hour (add this field when spot=true). Azure exact GPU shape is
attested by the external scheduler probe; the REST adapter validates VM
size, image, location and NIC identity, not the GPU count of the size itself.

GCP intentionally supports N1 attachable NVIDIA accelerators only.
Integrated GPU machine families need a separate, validated mapping.
It checks the accelerator type's maximumCardsPerInstance, requests the
exact attachment count, no external access configuration, auto-delete boot
disk, and terminate-on-maintenance scheduling. Spot requests Delete
termination. The actual GPU shape and memory remain subject to independent
probe verification. The boot image must be preconfigured for secure node
bootstrap; no user data or arbitrary shell script is supplied. Ledger
pricing is a trusted estimate, not verified cloud billing. GCP Spot pricing
is not capped by this adapter. Configure provider-side budget controls.

Configure both worker provider keys to the executable:

```json
{
  "azure": ["/usr/bin/python3", "/opt/gryvia/services/capacity/cloud_adapters.py",
            "--config", "/etc/gryvia/providers.json", "--journal", "/var/lib/gryvia/cloud.sqlite3"],
  "gcp": ["/usr/bin/python3", "/opt/gryvia/services/capacity/cloud_adapters.py",
          "--config", "/etc/gryvia/providers.json", "--journal", "/var/lib/gryvia/cloud.sqlite3"]
}
```

Use dedicated provider resource groups/projects/zones with least-privilege
identities restricted to the intended resources, approved images and networks.
Prevent other principals or controllers from creating, replacing or mutating
these deterministic names, tags, labels and scopes.

## Lifecycle

The journal persists the exact create request and route before any cloud
mutation. Azure uses a conditional create-only PUT with If-None-Match "*";
GCP uses a deterministic instance name and UUID request ID. Both use
stable ownership metadata. The worker validates returned ownership,
the provider's immutable VM/instance UID and configured shape. No second
create is sent after an uncertain response, even if a GET is empty.
An expired command that was never attempted is atomically closed.

A running VM alone is not capacity. The optional shipped
[native Kubernetes inventory probe](GPU_PROBE.md) implements the contract. The trusted probe receives cloud
resource name, UID, scope, expected cluster, pool and probe_action
(inventory or drain). It must provide the existing independently attested
ready/drained response contract, including fresh exact GPU inventory,
exclusive capacity, data locality, and no workload/pending-submission
evidence before teardown. Provisioning failures and explicit stopped
states never publish ready capacity.

The adapter only deletes in response to the ledger's terminate command
and after matching the registered resource UID and ownership. Azure and
GCP name-based delete APIs do not provide a cross-service transaction with
the inspection; exclusive name ownership and IAM restrictions are
mandatory to prevent a resource replacement race between GET and DELETE.
The journal records an accepted deletion and requires two absent
observations at least 10 seconds apart before reporting absence.
Unknown deletion outcomes or externally deleted Spot instances without
accepted deletion evidence may require manual reconciliation.
No automatic re-create or refund occurs.

## Inventory refresh

Run periodically, using the same journal and config:

```sh
python cloud_adapters.py --config /etc/gryvia/providers.json --journal /var/lib/gryvia/cloud.sqlite3 --scan --capacity-db /var/lib/gryvia/capacity.sqlite3
```

Scan routes only matched ready pools, checks their registered cloud identity,
and refreshes independently verified inventory. Explicit unready state
fences the pool through the existing drain workflow. Missing or ambiguous
resources are not refreshed; stale inventory blocks new admissions.
The optional [host interruption worker](CLOUD_INTERRUPTION.md) provides
Azure/GCP metadata polling and durable event intake. Managed event subscriptions
and authenticated telemetry delivery remain operator integrations.

## References and validation

- Azure VM create/update: https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/create-or-update
- GCP Spot VM scheduling: https://cloud.google.com/compute/docs/instances/create-use-spot
- GCP instances insert: https://cloud.google.com/compute/docs/reference/rest/v1/instances/insert

Tests use simulated REST responses and probe receipts. Neither optional
credential package nor live cloud accounts, Kubernetes clusters or GPU
hardware were accessed. Actual cloud API schema, permissions, GPU
availability, bootstrap and readiness must be validated in staging.
