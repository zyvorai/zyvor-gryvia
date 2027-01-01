# Verified multi-cluster training disaster recovery

Two opt-in components complement the existing CheckpointGuard, S3 replica,
fenced checkpoint, and MultiKueue federation paths:

- An immutable, content-addressed archive for **generation-fenced fixed-world**
  checkpoint records, with verified inactive restore and RPO/RTO reporting.
- A guarded manager-side federation recovery policy for explicitly approved
  Workloads on a **dedicated, destination-only** MultiKueue configuration.

They require independent administrator orchestration. The GPU operator does
not verify remote storage bytes or create a remote trainer. Do not use a
health failure, API deletion acknowledgement, or elapsed timeout as evidence
that a partitioned source writer has stopped.

## Immutable recovery archive

Build or use a compatible PyTorch image with `fenced_checkpoint.py`,
`fenced_replica.py`, and (for S3) boto3 with conditional PUT support. Backups
from the legacy DCP or opaque checkpoint protocol are not accepted by this
tool. Create a new timestamped commit on the generation-fenced path first.
Existing fenced records without a commit timestamp remain usable locally,
but cannot qualify for RPO-aware backup.

```sh
python fenced_replica.py --archive s3://my-private-bucket/job-uid backup \
  --root /data/fenced-source --store-id source --job-uid example-job \
  --model-digest "$MODEL_SHA256" --dataset-digest "$DATASET_SHA256"
```

The returned manifest SHA256 identifies an immutable recovery point. Each
rank blob is stored under its digest; manifest publication occurs only after
all uploaded objects have been read back and verified. Conditional S3 PUT
(`IfNoneMatch="*"`) or atomic file creation prevents protocol overwrites.
A compatible server/SDK is required; unsupported conditional PUT or any
unexpected write error fails without falling back to an unsafe overwrite.
There is no mutable latest pointer; persist the manifest ID in your
trusted incident/catalog system. Backups can be retried idempotently.
Interrupted uploads may leave unreferenced objects, but never a published
partial manifest. Object retention/GC is intentionally an external operation.
Restrict access and configure encryption, versioning/retention and object
immutability as appropriate; content addressing is not authentication.
Each opaque rank object is limited to 4 GiB. The source lock is held while
backing up; schedule replication during a cooperative checkpoint pause or
after stopping training. This is not asynchronous high-throughput DCP I/O.

Verify every byte and project objectives:

```sh
python fenced_replica.py --archive s3://my-private-bucket/job-uid verify --manifest "$MANIFEST"
python fenced_replica.py --archive s3://my-private-bucket/job-uid report \
  --manifest "$MANIFEST" --incident-at "2027-01-01T12:00:00Z" \
  --rpo-seconds 300 --rto-seconds 1800 --transfer-bytes-per-second 100000000 \
  --startup-seconds 120
```

RPO is incident time minus the original commit timestamp, even after storage
handoff; the timestamp is the trusted source's commit clock, not upload time.
RTO is elapsed incident time plus a caller-supplied transfer and startup/queue
estimate; it is **not** measured recovery latency or an SLA. Clock
synchronization and representative throughput estimates matter.

## Restore after external fencing

An administrator independently fences the source (including checkpoint and
other output writers), checks the source's last authorized generation, and
verifies the selected archive. This may require an out-of-band power fence
or externally enforced writer lease. Create a protected approval JSON file:

```json
{
  "manifestSHA256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "sourceStoreID": "source",
  "destinationStoreID": "target",
  "sourcePermanentlyFenced": true,
  "sourceFencedGeneration": 3,
  "fenceReference": "incident-123-fence",
  "incidentAt": "2027-01-01T12:00:00Z",
  "fencedAt": "2027-01-01T12:03:00Z",
  "approvedAt": "2027-01-01T12:05:00Z",
  "rpoSeconds": 300
}
```

Use real values. The approval is an operator attestation, **not** a hardware
fencing verifier; only trusted supervisors may supply it. It must bind the
specific manifest and destination, include a fresh approval (one hour), and
satisfy the RPO. The target store must be new/inactive. Restore streams into
staged rank files, verifies every digest and the commit, and only then writes
its inactive state. If interrupted, retry the same restore on the same
target; it cannot overwrite an active or unrelated store.

```sh
python fenced_replica.py --archive s3://my-private-bucket/job-uid restore \
  --root /data/fenced-target --store-id target --job-uid example-job \
  --model-digest "$MODEL_SHA256" --dataset-digest "$DATASET_SHA256" \
  --manifest "$MANIFEST" --approval-file /secure/incident-123.json
```

Activate via `fenced_checkpoint.py begin --expected-generation 3
--attempt attempt-4 --world-size <original-world-size>` (using the same
target store identity flags). Inject generation 4 and the attempt into the
replacement trainer. Do not restart the source after approval. Store IDs
must be unique and approvals authorized by an external supervisor; copying
the approval to another identically named store would defeat the protocol.

## Guarded federation redispatch

The existing federation controller's legacy timeout fencing behavior is
unchanged for non-enrolled workloads. It is not a split-brain proof. To use
the new path, enable `aiOperator.federation.failover` and its normal flags,
then set the following annotation on the manager's Kueue Workload *before*
any failure, using the UID of the actual GryviaFederation:

```yaml
metadata:
  annotations:
    gryvia.io/verified-recovery-federation: REPLACE-FEDERATION-UID
```

Enrolled workloads are excluded from Gryvia's legacy timeout/delete path even
if the new policy is absent. Once the verified policy annotation is present,
that federation runs only guarded recovery: non-enrolled workloads are not
moved by it. Finish or review any in-flight legacy failover before enabling the policy. Configure an administrator-controlled dedicated
LocalQueue/ClusterQueue with one MultiKueue AdmissionCheck. Exclude the failed
source from its MultiKueueConfig and make the approved destination the **only**
cluster before the controller can mutate the Workload. This must be an
isolated recovery queue, not a shared queue where changing dispatch would
unexpectedly relocate unrelated jobs. Kueue's independent lost-worker
behavior is not intercepted by this controller: for strict end-to-end DR,
prevent independent redispatch until the externally enforced source fence
and destination preparation are confirmed. Test the deployed Kueue version.

After independently verifying the backup and preparing inactive destination
storage, add an administrator-owned policy to the GryviaFederation. Example
annotation:

```yaml
metadata:
  annotations:
    gryvia.io/verified-recovery-policy: |
      {
        "rpoSeconds": 300,
        "rtoSeconds": 1800,
        "evidenceMaxAgeSeconds": 600,
        "approvals": [{
          "namespace": "tenant-example",
          "workload": "job-train",
          "workloadUID": "REPLACE-WORKLOAD-UID",
          "source": "worker1",
          "destination": "worker2",
          "incidentAt": "2027-01-01T12:00:00Z",
          "checkpointAt": "2027-01-01T11:59:00Z",
          "fencedAt": "2027-01-01T12:03:00Z",
          "replicaVerifiedAt": "2027-01-01T12:04:00Z",
          "approvedAt": "2027-01-01T12:05:00Z",
          "manifestSHA256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "fenceReference": "incident-123-fence",
          "sourcePermanentlyFenced": true
        }]
      }
```

The incident timestamp must equal the federation's observed
`status.clusterStatus[].unhealthySince` for this failure streak. Up to 16
approval records are accepted, but at most one transition occurs per
reconciliation. The controller checks source failure threshold, destination
health, explicit workload UID and enrollment, RPO, approval freshness,
and the actual LocalQueue / ClusterQueue / AdmissionCheck / MultiKueueConfig
chain, before deactivating. It persists a digest of the exact approval and
manifest ID on the workload, then uses an optimistic resourceVersion patch.
After an explicit Kueue Evicted condition, quota release and removal of the
source admission, the same approval and exact routing chain must still be
valid before reactivation. A changed/stale approval halts progress; an
operator must inspect before manually recovering the inactive workload.
No source remote deletion, automatic failback or lease-time inference.
Status condition `VerifiedRecovery` and events report the requeue milestone;
RTO breach is reported at requeue, not completion of restoration. Workload
enrollment and proof are retained after requeue to prevent legacy replay.

The controller does not independently verify the checkpoint bytes, actuate
an external power fence, reserve target GPUs, activate the target generation,
or guarantee Kueue's own behavior. Cross-object reads and queue validation
are not atomic with Kueue or reservation updates. Do not change queue
configuration concurrently; arrange target storage, GPU quota/reservation,
credentials, and trainer generation separately. The policy is deliberately
limited to simple dedicated queues with one MultiKueue check.

## Validation

The Python regression suite exercises a local file archive and a simulated
S3 conditional API, corruption, incomplete backups, interrupted restore,
original commit timestamps and identity/RPO gates. Go controller tests
exercise evidence, guarded dispatch, phase transition, and legacy exclusion.
A real compatible S3 endpoint, two Kubernetes clusters with the deployed Kueue
version, and live GPU/restore tests are required before production.
