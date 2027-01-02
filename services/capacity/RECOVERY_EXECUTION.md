# Native fenced checkpoint restoration and workload execution

This optional worker automates the approved **destination** side of the
existing recovery transfer. It does not manufacture source-fence evidence,
capture new checkpoints, or decide that a disconnected source is dead.
Follow [RECOVERY.md](RECOVERY.md) to register the original trainer, confirm
its terminal Job receipt and permanent source storage/execution fence,
verify an immutable archive and admit the destination reservation.

## Provision a private destination store

The trusted supervisor must mount a fresh, private filesystem on the
destination cluster. Its local root must refer to exactly the same private
storage as the named, Bound PVC in the target tenant namespace. Provide
working file permissions for the trainer's non-root UID and storage that
honors flock, atomic rename and fsync across clients. Do not reuse a source
store, shared writable archive, or another recovery's PVC. Use RBAC and
admission policy to restrict PVC creation/replacement, mounting, arbitrary
workload access and direct node binding. The supervisor's independent mount
attestation is mandatory; the worker cannot prove that two mount paths are
the same physical filesystem.

Create a protected JSON config, using the actual target store, destination
cluster/namespace, existing PVC UID, and approved image digest. The image
must contain a trainer compatible with the existing fenced checkpoint
protocol and the exact checkpoint payload, and the command must launch
one rank per allocated GPU with no self-elected generation or automatic
rank-group retries. Example:

```json
{
  "root": "/mnt/private-recovery-store",
  "archive": "file:///mnt/immutable-checkpoints",
  "pvc": "recovery-checkpoint",
  "pvc_uid": "actual-pvc-uid",
  "cluster": "secondary",
  "namespace": "alice",
  "store_id": "secondary-store",
  "mount_attested": true,
  "image": "registry.example/trainer@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "command": ["torchrun", "--nproc-per-node=2", "--max-restarts=0", "fenced_train.py"]
}
```

The archive is an administrator-approved file URI or existing optional S3
archive adapter. It is read by the supervisor, never mounted into the
trainer. Mount the destination root itself, not an unrelated subdirectory.
The existing fenced_train.py example consumes the injected
GRYVIA_FENCED_ROOT, GRYVIA_FENCED_STORE_ID, GRYVIA_FENCED_GENERATION,
GRYVIA_FENCED_ATTEMPT, GRYVIA_JOB_UID, GRYVIA_MODEL_DIGEST,
GRYVIA_DATASET_DIGEST and GRYVIA_TRAIN_DEVICE environment variables.

## Enroll and reconcile

```sh
python recovery_worker.py --db /var/lib/gryvia/capacity.sqlite3 enroll alice recovery-hold --config recovery-runtime.json
python recovery_worker.py --db /var/lib/gryvia/capacity.sqlite3 tick
python recovery_worker.py --db /var/lib/gryvia/capacity.sqlite3 status
```

Run tick periodically on the trusted destination storage supervisor while
the same protected ledger is available. The worker pins the archive,
store, claim UID, mount, approved trainer and deterministic attempt. It
rejects configuration drift, reused PVC UIDs within a cluster, duplicate
store IDs, overlapping roots and a previously prepared target binding.
A managed target cannot be prepared until restore activation succeeds.

The worker:
1. Waits for active admitted target capacity and a still-fresh source-fence
   approval. Rechecks pool health, quota capacity, mappings and expiry.
2. Imports the manifest into the fresh destination; the existing immutable
   verifier checks every rank's length and SHA-256. Checks imported lineage
   and rank count.
3. Records a durable activation claim and starts exactly the approved next
   generation using the existing checkpoint CAS. A crash after activation
   is reconciled only for the same generation, attempt and immutable import.
4. Checks the committed generation and checkpoint before binding the
   digest-pinned trainer. Adds one writable checkpoint PVC and exact fenced
   environment, then enrolls in the existing one-shot Kubernetes executor.

Run the existing executor (see [EXECUTION.md](EXECUTION.md)). Its token
requires PVC get permissions in addition to its existing Job/Pod/Node
permissions. Before creating any recovery Job it verifies PVC UID, name,
namespace, Bound status and absence of a deletion timestamp. It verifies
the exact mount, environment, image, command, GPU and binding fields when
reconciling returned Jobs. Normal jobs still reject unexpected volumes and
environment. API admission and exclusive PVC ownership must close the
race between PVC GET and Job admission. The executor preserves its
existing conservative create ambiguity, timeout and fence behavior.

The worker will not silently renew stale approval or supersede an
unexpected generation. Pending outcomes require operator inspection of
the ledger, storage and archive; no automatic cleanup or destructive retry
is performed. If the approval expires after a crash, obtain a separately
reviewed recovery plan; never edit the approval timestamp. Legacy manual
recovery remains supported if the worker was never enrolled.

## Validation

Local tests exercise real checkpoint bytes and generation CAS plus simulated
Kubernetes Job/PVC APIs. No live GPU training, PVC mount equivalence,
storage/network source-fence enforcement, real Kubernetes admission or
cloud bootstrap was tested. Autonomous replacement provisioning and
training-specific checkpoint capture remain separate work.
