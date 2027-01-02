# Cloud bursting and interruption lifecycle

This module implements an operator-approved cloud burst control plane, not a
cloud SDK or a deployment of provider infrastructure. It shares the SQLite
federation database. Tenant forecasts do not spend money. Only an admin can
create intents, configure offers or reconcile provider state.

## Planning and admission

Forecast a single future demand window using the same exact SKU, resource,
VRAM, region policy and dataset constraints as federation admission. The
deficit is relative to the largest eligible existing pool, not an aggregate
of unrelated pools. If quota permits and no suitable pool already fits, rank
eligible immutable provider offers by estimated cost, on-demand preference
at equal cost, lead time and offer ID. Provision the full gang in one pool.
Spot is opt-in. Reject offers that cannot meet the requested start, budget
or per-offer concurrent capacity cap. All rates and charges use the same
deployment-wide currency: microcurrency/accelerator-second and microcurrency.

The spend estimate includes the interval from approval through requested end.
It is not an invoice or a hard external spend cap: provider billing minimums,
delays, transfer/storage fees, interruptions and cleanup overruns are not
included. Admin must enforce provider-side budgets, attest catalog capacity
and retire stale offers. Limits are per offer; never create overlapping
offers representing the same provider quota without independent accounting.
Pending/draining/terminating intents conservatively count against tenant
quota during forecast; federation quota separately governs actual holds.

## HTTP endpoints

All routes use authenticated JSON POST under /v1/burst/. Admin calls for a
specific tenant must include tenant; tenant tokens cannot impersonate others.

| Endpoint | Fields | Access |
|---|---|---|
| offer | id, provider, region, resource, sku, memory, rate, max_count, lead (seconds), spot (boolean), datasets | admin |
| retire | id (offer) | admin |
| forecast | federation plan fields, optional allow_spot (default false) | tenant/admin |
| create | forecast fields plus id | admin |
| get | id | tenant/admin |
| commands | optional limit, action (provision/checkpoint-and-drain/terminate) | admin |
| ready | id, instance, cluster, pool, observed | admin |
| allocated-unready | id, instance | admin |
| failed | id, confirmed_no_allocation (true) | admin |
| drain | id, optional notice_deadline | admin |
| drained | id, confirmed_no_workloads (true) | admin |
| terminated | id, instance, confirmed_absent (true) | admin |
| reclaim | empty object | admin |

## Adapter contract and recovery

The adapter repeatedly pulls commands. Ordering prioritizes drain notifications
and their earliest deadlines, then teardown, then new provisioning. A command
ID is deterministic for each tenant/intent/action and survives restarts.
Provider operations MUST be idempotent and tagged with this identity; multiple
pollers are allowed to see the same command. Persist or discover cloud resource
identity before reporting. An instance identifier must be globally unique
across providers (use an opaque, provider-namespaced identifier). This service
does not lease commands or guarantee exactly-once side effects. Use provider
idempotency tokens and reconcile uncertain responses before retrying.

The provision command includes create_by and allow_create. When the deadline
has passed, the adapter must not initiate new capacity; reconcile existing
or in-flight creation by command identity. Report failed only when the provider
confirms no allocation exists and no outstanding operation can create one.
Report allocated-unready for a partial/unusable allocation that requires
cleanup; this never publishes a GPU pool.

Report ready only after independently verifying provider, actual region, SKU,
device-plugin resource, accelerator count, memory, datasets and exclusive
ownership. Report observed within 30 seconds. Ready creates a tenant-exclusive
pool atomically, scoped to the intent's expiration. It rejects existing pool
identities rather than adopting them. The collector must refresh observations
through the federation pools endpoint; refreshing cannot override tenant
scope or a drain fence. A late or excluded-cluster allocation is fenced rather
than offered for placement. A tenant uses normal federation reserve to acquire
a hold against eligible capacity; readiness alone is not a hold or a Job.

For spot notice, call drain with the provider deadline. This permanently fences
the associated pool against new holds, even if fresh inventory arrives.
The command asks the adapter to checkpoint and drain via the existing
scheduler/checkpoint control plane. Use reclaim periodically to fence pools
whose intended lease has ended. Already accepted holds are not cancelled.
Drained requires explicit external confirmation that workloads are absent and
refuses termination if any existing hold is unexpired, including future holds.
Only then does terminate become available. Report terminated only after
provider confirmation of absence. A forced spot loss may invalidate existing
holds before expiry; this ledger does not release them early or promise
checkpoint success. An adapter must notify affected owners and reconcile loss.

## Deployment boundaries

Use disjoint accelerator pools exclusively managed by Gryvia, authenticated
trusted collectors, and a provider adapter with least-privilege credentials.
No live AWS/Azure/GCP adapter, cloud API call, workload dispatch, checkpoint
verification, automatic job migration, real billing enforcement or hardware
test is included. The operational service needs a scheduler bridge, adapter
integration, rate limiting, durable audit logs and HA design before production.
Run the capacity service tests locally with python -m unittest discover -v.

For optional risk-triggered, separately budgeted non-Spot replacement provisioning, see [Standby](STANDBY.md).
