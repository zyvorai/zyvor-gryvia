# Opt-in GPU procurement orchestration

The procurement controller converts authorized, price- and supply-backed
choices into durable [burst intents](BURSTING.md). Existing native provider
adapters and the burst worker perform actual creates, verify GPU readiness,
checkpoint/drain workloads and confirm resource absence before cleanup.
It does not purchase provider commitments, call a cloud API directly or
migrate a running workload. Existing checkpoint recovery and isolation
remain mandatory for workload failover.

## Operator workflow

Use the same capacity database, approved offers, provider adapter routes,
[price mappings](CLOUD_QUOTES.md) and [supply mappings](CLOUD_SUPPLY.md).
Configure the adapter's exact single-VM GPU shape and price ceiling as
applicable, deploy a trusted capacity supply attestor and read-only quota
collectors, and collect fresh evidence before enabling procurement.
Every intent is a single exact-shape VM; multi-instance gangs are not
supported by this execution path.

```sh
python procurement.py --db capacity.db limit --request limit.json
python procurement.py --db capacity.db arm --request policy.json
python procurement.py --db capacity.db demand --request demand.json
python procurement.py --db capacity.db tick --request tick.json
python procurement.py --db capacity.db status --request status.json
python procurement.py --db capacity.db cancel --request status.json
```

Protected administrator JSON inputs:

* limit: tenant, max_gpus (concurrent managed GPU commitment), max_charge
  (cumulative estimated micro-USD commitment). The immutable tenant limit
  covers procurement-managed attempts only, not separately created burst
  intents or external cloud activity.
* arm: tenant, job (unique policy identifier), request (normal burst
  request), offers (exact approved offer IDs), activate_at (Unix seconds,
  not later than request.start), optional max_attempts (default 2),
  max_age (300), min_samples (3), launch_window (30), mode (scheduled or
  demand), primary (offer ID) and diversity (region, provider or either).
  The optional primary constrains alternatives to distinct approved
  logical regions/providers; the controller never releases or moves the
  source. Activation is the earliest permitted provisioning time;
  request.start is the latest admission time and request.end is the
  expiry. A policy and its offer mappings are immutable.
* demand: tenant, job, observed, gpus (expected GPU demand), reference.
  Only demand-mode policies accept independently produced, trusted demand
  predictions; a fresh prediction must meet the full gang size before
  creating or authorizing an intent. The controller does not itself
  train a demand forecasting model.
* tick: optional limit (default 100) and after (tenant/job cursor).
  Schedule the tick and burst worker externally. Follow next_after until
  null. Simultaneous ticks are serialized by the SQLite write transaction.
* status/cancel: tenant, job. Cancellation blocks new authorization,
  fences already-ready tracked pools and leaves unknown pending creates
  for existing provider reconciliation; never declare absence locally.

## Guardrails and semantics

The planner starts from the normal federation and burst forecast, so
local placement, tenant quotas, region/dataset policies, immutable offer
caps, shape and deadlines still apply. It further requires fresh prices,
a conservative positive supply forecast, and known quota headroom.
It subtracts outstanding uncertain allocations and allocations newly
admitted since the relevant observation, including shared mapped account
regional/global quota metrics across offers. Unmapped uncertain
allocations in the same provider block procurement. Provider usage may
already count these allocations; conservative double subtraction is
intentional. Neither quota nor supply evidence reserves physical GPUs.

An atomic transaction records the selected ordinary burst intent and the
larger of approved compute estimate and observed whole-instance compute
estimate. Every attempt counts permanently against the tenant and job
estimated commitment limits, including confirmed failed attempts. No
automatic refunds or budget reset are implied. The accounting intentionally
errs on the side of not retrying. These are *estimate limits*, not a
guarantee of actual cloud billing: discounts, variable pricing, storage,
network, taxes, minimum billing increments and provider charges after
cleanup delays are not enforced by this ledger.

The existing worker checks authorization immediately before reconciliation.
A short launch deadline is bounded by price/quota/supply freshness, supply
projection horizon, configured launch window and provisioning deadline.
The exact price, quota and supply observation versions are pinned; a newer
observation invalidates new-create authorization instead of silently
extending it. Adapters also get the shorter create-by deadline. Demand
withdrawal, cancellation and retired offers revoke create authorization.
An in-flight cloud call cannot be atomically cancelled by a SQLite change;
a late allocation after cancellation or the admission deadline is fenced
and drained. A cloud timeout never means absence. Another attempt is
permitted only after confirmed no allocation or verified termination of
a previously unadmitted allocation; attempts never reuse a prior offer.
Once a pool was admitted, the policy will not retry even after termination.
Use the separate recovery protocol for running workload replacement.

The usual worker and expiry fencing reclaim tracked allocations.
Cancellation and expiry do not override unexpired holds, checkpoint/drain
verification, or provider absence verification. Untracked cloud resources
are not blindly discovered and deleted. Deployment-wide billing limits,
cross-database distributed quota locking, external orphan inventory,
live provider testing and authenticated demand/supply feeds remain
operator responsibilities.

## Testing

```sh
python -m unittest test_procurement -v
python -m unittest discover
```

The tests use local SQLite and simulated provider responses. Production
provisioning requires explicit operator opt-in and configured cloud access.

For homogeneous multi-node AWS/GCP reservations with shared estimate
budgets and coordinated rollback, see [Gangs](GANGS.md).
