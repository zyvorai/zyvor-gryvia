# Gryvia capacity commerce prototype

Python 3 standard-library module. Run `python -m unittest -v` in this directory.

Persistent SQLite reservation ledger, atomic admission, deterministic best-fit placement,
per-tenant aggregate quotas, half-open UTC epoch-second reservation windows, immutable
price snapshots and exact integer reservation-based charge calculations. Memory is MiB;
shares are thousandths of one GPU; rates are microcurrency per full GPU-second and
charges are nanocurrency. No currency conversion or actual usage telemetry is performed.

This is a trusted internal library, not an authenticated public API. It does not configure
hardware, enforce GPU isolation, intercept CUDA, implement GPU overcommit, or launch
workloads. Use only devices whose capacity is exclusively controlled by the integration.
Before deployment, connect scheduler admission and device allocation, reconcile runtime
state, add tenant authentication, cancellation/expiry lifecycle and hardware-backed
isolation (e.g. MIG), plus usage telemetry and invoice reconciliation. SQLite provides
single-database serialization; distributed HA requires a separate design. Never treat
these logical shares as proof of physical isolation.

## HTTP service (Python 3.9+)

Run tests: `python -m unittest -v` from this directory.
Set `GRYVIA_ADMIN_TOKEN` to a random secret of at least 32 characters;
set `GRYVIA_TENANT_TOKENS` to a JSON mapping of tenant IDs to distinct
random secrets of at least 32 characters. Run `python api.py`.
The service listens on loopback only; put it behind an authenticated TLS
reverse proxy if exposing it. SQLite is intended for a single host.

All POST endpoints require JSON and Authorization: Bearer TOKEN.

| Endpoint | Fields | Access |
|---|---|---|
| /v1/gpus | id, memory (MiB), shares (default 1000), rate (microcurrency/full-GPU-second) | admin |
| /v1/tenants | id, memory, shares | admin |
| /v1/reservations | id, memory, shares, start, end | tenant/admin |
| /v1/statements | start, end | tenant/admin |
| /v1/inference/events | tenant, id, model, timestamp, input_tokens, output_tokens, input_rate, output_rate | admin/trusted collector |
| /v1/inference/statements | start, end | tenant/admin |

Admin requests to tenant-scoped endpoints must include tenant. Tenant requests
are scoped by token. Times are UTC Unix seconds; intervals are half-open.
Inference rates are nanocurrency/token. No actual payment processing is done.
Reservation IDs are globally unique; clients should generate random IDs.

This is an accounting prototype, not a GPU runtime: reservations do not launch
workloads, enforce VRAM isolation, provide CUDA remoting, or implement GPU
oversubscription. The inference ledger accepts trusted reported usage and does
not instrument vLLM itself. Production requires integration with the existing
scheduler, workload reconciliation, OIDC/RBAC, rate limiting, audit logging,
HA storage, and hardware testing. Never expose this development HTTP server
as a public endpoint.

## Federated whole-accelerator reservations

The federation ledger is separate from the fractional local GPU ledger.
**Never register the same physical capacity in both**, or in multiple federated
pools. An administrator reports per-pool **total** exclusively managed capacity
(not free capacity net of holds) and a trusted per-tenant region allowlist and
concurrent accelerator quota. All prices must use one deployment-wide currency.

| Endpoint (/v1/federation/) | Fields | Access |
|---|---|---|
| pools | cluster, pool, region, provider, resource, sku, count, memory (MiB per accelerator), rate (microcurrency/accelerator-second), observed, ready, datasets (list) | admin |
| policies | tenant, gpu_limit, regions (nonempty list) | admin |
| plan | resource, sku, count, memory, start, end, max_charge (microcurrency), optional regions, datasets, exclude_clusters (lists) | tenant/admin |
| reserve | plan fields plus id | tenant/admin |
| get | id | tenant/admin |
| cancel | id | tenant/admin |

Admin-scoped plan/reserve/get/cancel additionally require tenant. Requests use
server time and require observations no older than 30 seconds. Plans are
advisory; reserves rerun admission under a SQLite write transaction. Each gang
fits a single exact SKU/resource pool; cost, then best fit and stable pool
identity determine placement. Tenant sovereignty policy cannot be widened by
a request. Dataset labels are administrator attestations, not replication or
data access controls. Exclude a failed cluster for alternate placement estimates;
this does not migrate or release an existing hold. Capacity reductions and
unready observations prevent new admissions when insufficient but do not
erase earlier commitments. Hold prices are immutable, and cancellation is
idempotent only for unstarted holds. A cancelled ID cannot be reused.

This is a single-host accounting and planning service. It requires trusted
inventory collectors, a single currency, disjoint dedicated pools, external
scheduler admission/reconciliation and appropriate physical topology validation.
It does not guarantee future supply, dispatch or migrate jobs, enforce cloud
sovereignty outside the ledger, provision cloud GPUs, or offer multi-writer HA.
It intentionally does not expose tenant policy mutation or active hold release;
those require an explicit scheduler-safe lifecycle.

## Cloud bursting

See [BURSTING.md](BURSTING.md) for the durable, admin-approved cloud burst
workflow, full-gang deficit forecasts, tenant-scoped provider pools, spot
interruption fencing, and guarded reclamation. Provider commands are durable
but require external cloud and scheduler adapters; cloud calls and live
workload migration are not implemented.

## Provider reconciliation and workload preparation

See [RECONCILIATION.md](RECONCILIATION.md) for the executable adapter protocol,
durable reconciliation worker, and reservation-backed single-node Kubernetes
Job preparation. Neither the worker nor the ledger supplies provider SDK
implementations or submits Jobs; trusted external adapters are required.

## Demand forecasting and benchmark rightsizing

See [ELASTICITY.md](ELASTICITY.md) for historical demand forecasts,
transactional approval of eligible burst proposals, and SLO-gated benchmark
rightsizing. These are control-plane recommendations and approved intents,
not live scheduler changes or measured savings.

## GPU quarantine and checkpoint recovery

See [RECOVERY.md](RECOVERY.md) for persistent pool quarantine, incident
clearance guards and a local verified-archive recovery placement workflow.
It atomically replaces a reservation only after verified checkpoint evidence
and independently confirmed source termination/fencing; trainer restart
and storage mounting remain operator-controlled.

The provider adapters can use the optional [native Kubernetes GPU inventory and drain probe](GPU_PROBE.md).

Azure/GCP host interruption detection, event intake and replacement advisories: [Cloud interruption worklist](CLOUD_INTERRUPTION.md).

Native fenced checkpoint restoration and trainer execution enrollment: [Recovery execution](RECOVERY_EXECUTION.md).

Native GPU host bootstrap and controlled inventory publishing: [GPU bootstrap](GPU_BOOTSTRAP.md).

Proactive Spot standby provisioning and isolated recovery capacity: [Standby](STANDBY.md).

Native lifecycle risk analytics and quote-backed GPU capacity recommendations: [Spot intelligence](SPOT_INTELLIGENCE.md).

Read-only cloud pricing discovery, dynamic quote ledger and whole-instance GPU procurement advisory: [Cloud quotes](CLOUD_QUOTES.md).

Regional GPU supply evidence, native account quota collectors and diversity-aware failover recommendations: [Cloud supply](CLOUD_SUPPLY.md).

Budget-controlled GPU procurement, demand-triggered prewarming and reconciled cross-provider retries: [Procurement](PROCUREMENT.md).

Coordinated multi-node GPU capacity reservations, partial allocation rollback and read-only AWS orphan inventory: [Gangs](GANGS.md).
