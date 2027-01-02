# Azure/GCP interruption intake and replacement worklist

This optional local worker reads Azure Scheduled Events and GCP preemption
metadata directly on the managed VM and converts actionable events into
durable, identity-checked interruption receipts.

## Host side

Run as part of the trusted provisioning/host supervisor at a short interval.
The command uses fixed link-local metadata endpoints, no proxies or redirects,
short request timeouts, and bounded responses.

```sh
python3 cloud_interruptions.py collect --provider azure
python3 cloud_interruptions.py collect --provider gcp
```

Output is a JSON array: zero or more notices with provider, scope, VM name,
immutable VM UID, event ID, kind and local observation time. Azure filters
Scheduled/Started Preempt, Terminate, Redeploy, Reboot and Freeze events by
the actual local VM name. GCP uses the instance preempted metadata value and
the UID as the event identity. Absence of events is not proof of health.
No scheduled event is acknowledged to the provider and no countdown is
guessed: an interruption may occur before the operator receives the notice.

Reference:
- https://learn.microsoft.com/en-us/azure/virtual-machines/linux/scheduled-events
- https://learn.microsoft.com/en-us/azure/virtual-machines/instance-metadata-service
- https://docs.cloud.google.com/compute/docs/instances/create-use-spot

## Trusted control plane

Deliver each array element through the administrator-controlled authenticated
host telemetry channel. The receiver **must** verify that the sender is
authorized to report the corresponding immutable cloud allocation identity.
This CLI is not a public webhook, cryptographic attestation, or transport
implementation. Never allow ordinary tenant workloads to submit events.
Synchronize clocks; reports older than 60 seconds or from the future are
rejected.

Pass one verified event object on stdin to:

```sh
python3 cloud_interruptions.py accept --db /var/lib/gryvia/capacity.sqlite3 \
  --journal /var/lib/gryvia/cloud.sqlite3
```

The cloud journal must be the same one used by the Azure/GCP adapter. Intake
matches owner scope, VM name, immutable UID, durable launch token, route and
registered burst pool. It atomically fences admission, sets the intent to
draining, creates an incident compatible with the checkpoint recovery ledger,
and records the event. Identical event replays return the original receipt;
conflicting event IDs are rejected. Events never mark a workload stopped,
release its hold, remove the fence, or authorize deletion.

## Replacement readiness and cost advisory

```sh
python3 cloud_interruptions.py pending --db /var/lib/gryvia/capacity.sqlite3 \
  --journal /var/lib/gryvia/cloud.sqlite3
```

The persistent worklist includes active interrupted holds, remaining window,
binding state, and a hypothetical replacement plan after source reservation
release. It ranks currently fresh mapped pools outside the source cluster by
the existing federation estimated charge and fragmentation policy, honoring
GPU shape, tenant regions/quota, datasets, remaining estimated budget and
namespace mappings. Each hold is considered independently; competing holds
may target the same capacity. This is advisory only, and estimated budget
subtracts elapsed source time at the contracted rate, not actual billing.
No quota, capacity or spending is changed by the planning query.

Use the existing RECOVERY.md workflow: verify the immutable checkpoint and
permanent source execution/storage fence before atomically transferring
the reservation. No checkpoint creation/restore executor, automatic
replacement provisioning, event acknowledgement, host delivery service, or
automatic release of partial/unregistered allocations is included.

Unit tests simulate provider metadata, cloud journal and capacity DB.
Live provider metadata, credential transport and GPU/Kubernetes tests remain
staging requirements.
