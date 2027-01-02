# GPU quarantine and verified checkpoint recovery placement

This extension connects the single-host capacity ledger and optional Kubernetes
executor to the repository's existing immutable, generation-fenced checkpoint
archive protocol (see ../../docs/fenced-checkpoint-recovery.md and
../../examples/training/fenced_replica.py).

## Quarantine

A trusted operator reports an incident for an existing exclusive pool:
cluster, pool, incident, reason (ecc, xid, thermal, device-lost,
node-unreachable, maintenance or other), and observed UTC epoch seconds.
The active quarantine blocks federation placement, new Job preparation and
the optional executor's first create. Enrolled running Jobs are stopped by
the executor's existing UID-preconditioned foreground deletion policy.
**This does not capture a checkpoint before termination.** Use cooperative
checkpointing and existing guard controllers for checkpoints before faults.

Fresh inventory cannot silently clear quarantine. Identical incident reports
are idempotent, conflicting/stale reports are rejected, and there can be only
one active incident per pool. Clearance requires the matching incident ID,
a fresh healthy post-incident inventory observation, independent successful
diagnostics and no-workload confirmation, and no unexpired held reservations
(including future holds). Clearing quarantine never removes the independent
permanent cloud-drain fence. Incident records remain for audit.

Authenticated admin-only JSON POST routes under /v1/recovery/:

| Route | Fields |
|---|---|
| quarantine | cluster, pool, incident, reason, observed |
| clear | cluster, pool, incident, diagnostics_passed=true, confirmed_no_workloads=true |
| incidents | empty object |
| register | tenant, hold, logical_job, model, dataset, source_store, rpo |

Use local CLI for the same actions, with a protected JSON request file:

```sh
python recovery.py --db /var/lib/gryvia/capacity.sqlite3 quarantine --request incident.json
python recovery.py --db /var/lib/gryvia/capacity.sqlite3 incidents
```

This is a **ledger pool quarantine**, not automatic Kubernetes node cordon,
DCGM diagnostics or hardware reset. The operator must enforce physical
ownership, independently stop workloads, and validate the diagnostics.
A partitioned node must not be treated as stopped solely because its
inventory became stale.

## Recovery registration and verified archive

Before an incident, register the accepted source Job UID through its existing
submitted binding, plus immutable logical training job identity, model and
dataset SHA256 digests, source checkpoint store ID and RPO in seconds.
The existing fenced archive manifest must match those identities. This
integration assumes one rank per allocated accelerator and fixed world size.

For an incident, independently stop the old trainer and obtain a confirmed
finished workload binding receipt. Permanently fence its source storage
generation, revoke any obsolete writers and record the trusted fence
reference. The quarantine itself is not sufficient proof of that fence.

The administrator then prepares a local JSON request, for example:

```json
{
  "tenant": "alice",
  "source": "old-hold",
  "target": "recovery-hold",
  "archive": "file:///mnt/immutable-checkpoints",
  "manifest": "REPLACE_WITH_64_LOWERCASE_HEX_SHA256",
  "incident": "ecc1",
  "destination_cluster": "secondary",
  "destination_store": "secondary-store",
  "source_fenced_generation": 2,
  "fence_reference": "approved-source-fence",
  "fenced_at": 1798761660,
  "source_permanently_fenced": true,
  "start": 1798761900,
  "max_charge": 1000000
}
```

Replace the example timestamps, digest, references and budget with real
approved values; the start must be no earlier than current server time and
before the original reservation end. The CLI uses server time **after**
verification and does not honor a supplied now. Run:

```sh
python recovery.py --db /var/lib/gryvia/capacity.sqlite3 recover --request recovery.json
```

The CLI uses the existing fenced_replica verifier to hash the manifest,
COMMIT record and every rank blob from the immutable archive. The archive
URI is a local-supervisor input; there is deliberately no network recovery
endpoint accepting arbitrary filesystem or S3 paths. An S3 URI uses the
existing optional boto3 archive adapter. The CLI must run from the checkout
with examples/training available.

The verifier's output must match registered source storage, logical job,
model, dataset, fixed rank count and source fence generation. Checkpoint
commit must precede the incident and satisfy the registered RPO. The ledger
also requires an active source quarantine and independently confirmed
finished Job with the original UID.

A single SQLite transaction marks the source hold recovered and creates the
replacement hold for the remainder of its original window. Placement
preserves exact GPU resource/SKU/count/memory, tenant sovereignty and
dataset constraints; it excludes the failed cluster and requires trusted
node and namespace mappings in the requested destination. The additional
recovery cost ceiling is explicit. Admission failure rolls back source
release. The source and target holds retain immutable original accounting
records; this does not issue refunds or actual invoices. Repeating the
same recovery returns its existing target; changing inputs conflicts.

## Restore and restart

The result contains the target hold and restore_approval object compatible
with fenced_replica.restore. The supervisor must restore into the named
fresh inactive destination store and then explicitly begin a new generation
using the existing storage protocol. The restore approval has the existing
one-hour freshness limit; a replay returns that same approval, rather than
silently renewing source-fence authorization. Ensure archive availability
and re-verify its contents at restore. If the approval expires, stop and
request an independent supervisor review rather than editing its timestamp.

The optional [native recovery execution worker](RECOVERY_EXECUTION.md) can restore, activate and enroll the approved destination trainer using a pinned PVC. Without that worker, the target hold alone does not launch training: prepare a digest-pinned
recovery workload with the correct checkpoint mount, identity and fresh
attempt credentials, and explicitly enroll it in the executor if appropriate.
The standard Job renderer does not mount a checkpoint volume; a trusted
external scheduler/restore integration must provide storage. Never start an
old or replacement writer against the same unfenced external outputs.

## Validation and limits

The automated tests write real small rank checkpoint files, create a
content-addressed archive, verify it, transfer a logical reservation, import
the checkpoint into an inactive destination store, begin a new generation
and restore payload bytes. Other tests simulate corruption, concurrent
approval, insufficient budget, unconfirmed termination and quarantine.
No actual GPU failure, live Kubernetes node drain, cloud provisioning,
storage-class durability or training performance is validated by this PR.
Recovery uses independent admin approvals; automatic checkpoint capture remains external. The optional native worker orchestrates approved destination restore and workload enrollment.

Approved [standby pools](STANDBY.md) are hidden from ordinary placement until a matching verified recovery transfer consumes them.
