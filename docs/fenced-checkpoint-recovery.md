# Generation-fenced training checkpoint and storage handoff

Gryvia's existing DCP checkpoint/replication and checkpoint guard remain
unchanged. The optional `examples/training/fenced_checkpoint.py` protocol
addresses a different failure: a superseded rank may still be running on a
partitioned or returning node, and two attempts must not publish to the
same checkpoint timeline.

Use a dedicated private shared POSIX volume directory per job UID, model SHA256
and dataset SHA256. The volume must provide **cross-client flock, atomic rename
and durable fsync** semantics. Validate these requirements on the actual
storage class before relying on the protocol. Never point this at an existing
DCP or legacy checkpoint directory; it will refuse to adopt it.

## Protocol

- A trusted supervisor creates a generation with a compare-and-swap against
  the last generation. It shares the generation and unique attempt ID with
  every rank. An identical successful begin request can be replayed. Only
  one competing supervisor CAS can succeed.
- Each rank publishes an opaque payload and matching byte-size/SHA256
  manifest under its generation and training step. An identical publication
  may be retried; different bytes for an existing rank are rejected.
- Rank zero waits for all ranks, verifies all rank metadata and streams every
  payload's digest, then writes an immutable COMMIT and atomically swaps the
  persistent state pointer. No partial, mixed-generation, older or unverified
  step becomes recoverable. A retry after a lost response or an interruption
  between COMMIT and pointer publication is safe.
- A new authorized generation fences old attempts. The previous full commit
  remains recoverable while a new attempt is incomplete. Restore verifies
  every rank and the identity-bound manifest, then returns only the calling
  rank's opaque payload.
- Before moving storage, quiesce the source trainer, commit in its current
  generation, and permanently seal that source to one *logical destination
  storage ID*. Only then does the copy command transfer the verified commit
  over two mounted filesystems. It does not publish a destination pointer
  until every copied rank and manifest verifies; after an interrupted copy
  retry at the same destination. Destination remains inactive until another
  explicit begin CAS. Source stays sealed even on failure.
- The trainer example saves model and optimizer together. It uses
  `torch.load(weights_only=True)` for its own verified checkpoint payload
  and supports CPU/Gloo or CUDA/NCCL. A different world size is rejected:
  opaque rank blobs are not DCP reshardable.

This is cooperative training recovery and **cold storage handoff**, not
transparent CUDA process-memory capture, running GPU context migration,
automatic Kubernetes node drain, scheduler reservation, or automatic fencing
of a process's unrelated writes. Do not run old training attempts against
the same external output, data or status sinks; the supervisor must stop
them independently. The shared-volume lock is a protocol fence, not an
authentication layer. All writers and supervisors must be trusted and follow
it; storage IDs must be unique and bound to a single physical destination by
the supervisor. Cloning state files or bypassing the protocol defeats it.
Never treat a successfully copied byte stream as proof of application-level
restore unless tested. The protocol is intended for modest fixed-world
cooperative jobs: hashing and locking serialize publication and full
verification; it is not a high-throughput DCP substitute. Old generations
are retained for diagnosis; manage storage retention offline with the
trainer stopped. No automatic source unseal, cleanup or failback is provided.

## Example: authorize and run

Run the supervisor and trainer against the same mounted volume. Example
model/dataset hashes are placeholders; obtain immutable identities for real
training assets.

```sh
export GRYVIA_JOB_UID=example-job-uid
export GRYVIA_MODEL_DIGEST=$(printf 'a%.0s' {1..64})
export GRYVIA_DATASET_DIGEST=$(printf 'b%.0s' {1..64})
export GRYVIA_FENCED_ROOT=/data/fenced-source
export GRYVIA_FENCED_STORE_ID=source
export GRYVIA_FENCED_ATTEMPT=attempt-1
export GRYVIA_FENCED_GENERATION=1

args=(--root "$GRYVIA_FENCED_ROOT" --store-id "$GRYVIA_FENCED_STORE_ID" \
      --job-uid "$GRYVIA_JOB_UID" --model-digest "$GRYVIA_MODEL_DIGEST" \
      --dataset-digest "$GRYVIA_DATASET_DIGEST")
python fenced_checkpoint.py "${args[@]}" begin --expected-generation 0 --attempt attempt-1 --world-size 2
TOTAL_STEPS=10 CHECKPOINT_EVERY=5 torchrun --standalone --nproc_per_node=2 --max_restarts=0 fenced_train.py
python fenced_checkpoint.py "${args[@]}" verify
```

For a CUDA-enabled PyTorch/NCCL image, set `GRYVIA_TRAIN_DEVICE=cuda` and use
one process per assigned GPU. The existing elastic example image contains CPU
PyTorch only. A distributed deployment must supply a valid shared rendezvous
for its nodes and rank membership.

After a fault, the supervisor reviews the verified pointer and authorizes
the replacement fixed-world attempt with `begin --expected-generation 1
--attempt attempt-2 --world-size 2`; inject generation 2 and attempt-2 into
the replacement trainer. Do not allow torchrun autonomous restarts with stale
credentials.

## Example: sealed storage handoff

After the first attempt is stopped and its all-rank commit verified:

```sh
python fenced_checkpoint.py "${args[@]}" seal --generation 1 --attempt attempt-1 --destination-id target
python fenced_checkpoint.py "${args[@]}" transfer --destination-root /data/fenced-target --destination-id target
export GRYVIA_FENCED_ROOT=/data/fenced-target
export GRYVIA_FENCED_STORE_ID=target
export GRYVIA_FENCED_ATTEMPT=attempt-2
export GRYVIA_FENCED_GENERATION=2
args=(--root "$GRYVIA_FENCED_ROOT" --store-id "$GRYVIA_FENCED_STORE_ID" \
      --job-uid "$GRYVIA_JOB_UID" --model-digest "$GRYVIA_MODEL_DIGEST" \
      --dataset-digest "$GRYVIA_DATASET_DIGEST")
python fenced_checkpoint.py "${args[@]}" begin --expected-generation 1 --attempt attempt-2 --world-size 2
TOTAL_STEPS=20 CHECKPOINT_EVERY=5 torchrun --standalone --nproc_per_node=2 --max_restarts=0 fenced_train.py
```

The second attempt resumes the imported step; the original source can no
longer publish or begin. The supervisor must separately qualify checkpoint
storage durability, destination GPU reservations, workload topology, security
and disruption policy before any workload movement.

## Validation

```sh
cd examples/training
python -m unittest -v test_fenced_checkpoint
```

The repo-checks workflow includes a two-rank CPU torchrun test spanning a
sealed handoff and subsequent restore. The new protocol does not alter
existing DCP resharding, guard reporting, S3 replication or scheduler behavior.
CUDA/NCCL, network filesystems, and real node failures need live integration
testing before production use.
