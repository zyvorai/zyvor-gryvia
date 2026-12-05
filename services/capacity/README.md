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
