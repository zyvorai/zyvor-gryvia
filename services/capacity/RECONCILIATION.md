# Provider reconciliation worker and reservation-backed workloads

## Run the worker

The worker runs beside the capacity service against its **same local SQLite
database**. Configuring providers is an operator responsibility. For example,
create a protected JSON file mapping catalog provider names to absolute
executables and fixed arguments:

```json
{
  "aws": ["/opt/gryvia/adapters/aws"],
  "azure": ["/opt/gryvia/adapters/azure"],
  "gcp": ["/opt/gryvia/adapters/gcp"]
}
```

These are example paths, not shipped implementations. Start:

```sh
python burst_worker.py --db /var/lib/gryvia/capacity.sqlite3 --config /etc/gryvia/adapters.json
```

Use --once for a single reconciliation pass. The worker processes
checkpoint/drain, termination and provisioning in that order, calls reclaim,
and records durable attempt counts, retry deadlines and local execution
leases. Retry delays are bounded exponential backoff. A restarted worker
recovers expired leases. Output contains aggregate outcome counts, not SDK
error messages or tenant workload arguments. Configure one worker per
database for normal use; leases are a recovery aid, not exactly-once guarantees.

The adapter must be a trusted executable and receives one JSON command on
stdin. It writes one bounded JSON response on stdout. Nonzero exit, malformed
or contradictory responses, timeout and missing adapters leave the command
retryable. The subprocess is invoked with fixed argv, without a shell.
The worker's default timeout is 60 seconds and retry lease 360 seconds.
Adapters must not keep untracked child processes after timeout. Use
provider idempotency and persistent command tags even when running only one
worker. An expired lease or uncertain provider response is never proof that
a cloud resource does not exist. Command polling is bounded per action;
operators should alert on repeated retries and backlog.

## Adapter response contract

Always return the command_id verbatim. Valid status and fields:

| Action | Status | Additional fields |
|---|---|---|
| any | pending | none |
| provision | ready | instance, cluster, pool, observed, provider, region, resource, sku, count, memory, exclusive=true, datasets |
| provision | allocated-unready | instance |
| provision | absent | confirmed_no_allocation=true |
| checkpoint-and-drain | drained | instance, confirmed_no_workloads=true |
| terminate | absent | instance, confirmed_absent=true |

For ready, independently attest actual provider and region, exact device
resource, SKU, count and memory, exclusive pool ownership, and every
catalog dataset advertised by offer_datasets. observed must be fresh.
The worker cross-checks these fields but cannot independently verify a
malicious provider adapter. Do not call create when allow_create is false:
resolve by command identity and only declare absence after all in-flight
creates are resolved. A drain receipt never authorizes termination while
an unexpired hold exists. The worker retries until the ledger and external
state agree. See [BURSTING.md](BURSTING.md) for additional invariants.

## Reservation-backed single-node Job preparation

Authenticated JSON POST endpoints under /v1/workload/:

| Endpoint | Fields | Access |
|---|---|---|
| node | cluster, pool, node | admin |
| namespace | tenant, cluster, namespace | admin |
| prepare | tenant, hold, image, command | admin |
| get | hold (admin also supplies tenant) | tenant/admin |
| submitted | tenant, hold, uid, fingerprint | admin |
| finished | tenant, hold, uid, confirmed_no_workloads=true | admin |

The administrator must attest that the pool represents exactly one
exclusive Kubernetes node and that its hostname label is unique and
trusted. Mappings are immutable, and node/namespace reuse across pools or
tenants in a cluster is rejected. Only prepare inside an active hold window.
Preparation checks current inventory, readiness, dataset locality, fences,
and remaining concurrent capacity. It uses the existing restricted,
digest-pinned Job renderer, requests and limits the reservation's exact
accelerator count, and sets a deterministic Job name and binding fingerprint.
One reservation binds to one workload spec; conflicting requests cannot
overwrite the binding. Receipts associate the confirmed Kubernetes Job UID
and finish state. The API does not echo operator arguments to tenants.

Preparation is not an atomic Kubernetes submission. A trusted dispatcher
must recheck authorization immediately before apply, reconcile by deterministic
name and fingerprint (never create a second Job), verify actual Job UID and
spec, enforce exclusive scheduler admission and the **absolute reservation
end** annotated in the Job, and stop expired/fenced Jobs. The relative
activeDeadlineSeconds alone cannot enforce wall-clock expiry across delayed
scheduling. A late receipt records actual state, not permission to launch.
The dispatcher must not recreate a deleted or completed Job, and must resolve
in-flight submissions before attesting drain. The ledger never releases an
active hold just because a Job finished.

## Limits

This is a local control-plane integration with simulated provider and
Kubernetes-manifest tests. AWS, Azure and GCP cloud SDK implementations,
cluster discovery, Kubernetes API apply/delete, checkpoint verification,
workload recovery, real billing and physical GPU validation are not shipped.
Use provider-specific least privilege, protect both database and adapter
config, and validate all external reconciliation in staging before enabling
real spend or workloads.

## Optional Kubernetes execution worker

[EXECUTION.md](EXECUTION.md) describes the separate opt-in HTTPS Kubernetes
executor, durable one-shot submission claims, UID-guarded cleanup and
remaining production admission/deadline limitations. The preparation API
does not itself launch Jobs; explicitly enroll a prepared binding to use
the executor.

## Native AWS adapter

See [AWS_ADAPTER.md](AWS_ADAPTER.md) for the optional boto3 EC2 adapter,
durable launch journal, ready inventory refresh and trusted Spot warning
ingestion. It requires a separate scheduler readiness/drain probe and
live AWS staging validation.

## Native Azure and GCP adapters

See [AZURE_GCP_ADAPTERS.md](AZURE_GCP_ADAPTERS.md) for native ARM/Compute
Engine REST lifecycle adapters, exact multi-region route selection,
durable ownership claims and inventory refresh. This also requires a
trusted external readiness/drain probe and live provider staging tests.
