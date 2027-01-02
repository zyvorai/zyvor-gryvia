# Proactive Spot standby capacity and verified recovery handoff

The optional administrator-only standby worker converts an explicit
per-workload failover policy and a fresh trusted risk observation (or an
already-fenced draining Spot source) into one durable, non-Spot replacement
burst intent. It does not pretend to forecast actual provider interruption
probabilities. The operator or independently validated risk service supplies
the risk score, observation time and reference.

## Enable and arm

Use a protected supervisor JSON file for each CLI request. First establish
a separate per-tenant physical standby allowance, in addition to the
existing logical reservation quota:

```json
{"tenant":"alice","extra_gpus":8,"max_charge":10000000}
```

```sh
python standby.py --db /var/lib/gryvia/capacity.sqlite3 limit --request limit.json
```

The allowance caps outstanding standby GPU counts and full-window estimated
charges, including pending, ready, draining and terminating allocations.
It is not a cloud billing cap, a recurring budget or permission to exceed
tenant logical reservation quota. It remains charged conservatively until
confirmed provider absence/termination, even after successful handoff.

Arm a single held reservation on a known Spot-backed cloud burst:

```json
{
  "tenant":"alice",
  "source":"training-hold",
  "source_burst":"spot-burst",
  "providers":["aws","azure","gcp"],
  "offer_ids":["aws-ondemand-h100","azure-ondemand-h100","gcp-ondemand-h100"],
  "max_charge":5000000,
  "risk_bps":8000,
  "max_age":60,
  "max_lead":600,
  "launch_slack":30
}
```

```sh
python standby.py --db /var/lib/gryvia/capacity.sqlite3 arm --request policy.json
```

Policies are immutable. Configure only catalog offers with approved,
independent destination cluster routes, trusted provider adapters and
matching fixed GPU shape. The worker cannot infer a provider's cluster
destination from the catalog; a receipt in the excluded source cluster
is fenced and drained rather than admitted. The maximum lead includes
launch slack so the regular burst worker has time to issue the approved
create. Provider diversity is preferred over estimated charge, but only
among explicitly allowed non-Spot offers satisfying the budget, catalog
capacity, sovereignty and dataset constraints.

A fresh high-risk observation takes the following form (use real UTC epoch
seconds; no timestamp in a request overrides server time):

```json
{"tenant":"alice","source":"training-hold","observed":1798880000,"risk_bps":9000,"reference":"risk-monitor-observation-1"}
```

```sh
python standby.py --db /var/lib/gryvia/capacity.sqlite3 signal --request risk.json
python standby.py --db /var/lib/gryvia/capacity.sqlite3 tick
python standby.py --db /var/lib/gryvia/capacity.sqlite3 status
```

Signals are monotonic, bounded and idempotent. A trusted cloud interruption
that has already fenced the Spot source can trigger provisioning without a
separate risk observation. When a fresh independently mapped alternative
already meets the hypothetical recovery request, the worker avoids new
spend. It never creates a second intent for the same source. The regular
burst worker processes the selected intent, checks current authorization
before a create, reconciles unknown provider results, verifies readiness
and owns termination. No direct cloud calls occur inside the standby
worker.

## Isolation and recovery

A ready standby pool is scoped to the source tenant and hidden from normal
federation placement, including other reservations of the same tenant.
Neither staging nor a risk signal releases the original hold, opens the
target to another workload, marks the source dead, or grants permission
to restart training. Standby provisioning uses a separate explicit
physical overlap allowance; logical source and replacement holds cannot
both be admitted by this mechanism. Existing ordinary burst planning
may conservatively count in-flight standby intents in its pending quota.

The existing interruption and recovery workflows still require the
checkpoint manifest, confirmed terminal source Job and permanent source
execution/storage fence. AWS authenticated Spot events now atomically
record a quarantine incident along with the drain fence; Azure/GCP
interruption intake retains its existing recovery incident mechanism.

The verified Recovery.recover transaction exposes the standby only to its
matching source hold, checks ordinary destination capacity/quota, and
records its consumption when the replacement reservation is committed.
It may select another suitable mapped pool in the requested destination
instead. If recovery fails, the transfer and standby consumption roll
back. Follow [RECOVERY_EXECUTION.md](RECOVERY_EXECUTION.md) for the approved
checkpoint restore and trainer enrollment. No workload is started by
standby readiness alone.

## Stop and cleanup

```json
{"tenant":"alice","source":"training-hold"}
```

```sh
python standby.py --db /var/lib/gryvia/capacity.sqlite3 disarm --request disarm.json
```

Disarming is permanent for this source policy. If no create was attempted,
the regular adapter closes the pending intent; if an external create is
already in flight, do not assume absence. A late ready receipt is fenced
and goes through drain. If a ready standby remains unused after the source
hold ends, is cancelled or recovers elsewhere, regular reclamation fences
it and requests safe drain. Disarm cannot fence a standby already consumed
by a recovery workload. A create already claimed by an adapter may still
succeed after disarm; it is reconciled, never blindly retried or treated
as absent. Unknown partial allocations may still need external drain
attestation. Automatic retries with another offer are deliberately not
authorized by the same policy. No speculative second cloud launch occurs.

## Validation

Tests simulate risk signals, duplicate concurrent tick calls, catalog
selection, stale signals, budget limits, isolation, cancellation, late
ready receipt, reclamation, and actual checkpoint recovery consumption.
There is no live provider pricing, capacity reservation, GPU training or
cloud API execution in these tests. Operators must validate catalog rates,
lead times, actual quotas, and staging infrastructure before enabling.

An explicitly enabled [native historical intelligence policy](SPOT_INTELLIGENCE.md) can supply risk signals for the source offer.
