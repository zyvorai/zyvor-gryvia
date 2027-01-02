# Native GPU offer intelligence and historical Spot risk

This optional administrator-only capacity service adds native historical
instrumentation to the existing burst ledger, a bounded price/capacity
forecast over trusted quote observations, and opt-in risk signals for
armed [standby policies](STANDBY.md).

## Native lifecycle history

New burst transitions record their first durable timestamp in the same
transaction as the underlying state. Regular, elastic and standby requests
share this instrumentation. Repeated readiness, drain and authenticated
interruption receipts do not multiply sample counts. Existing allocations
without historical lifecycle events are **not** backfilled from mutable
updated timestamps.

Query a specific immutable catalog offer with a protected request file:

```json
{"offer":"aws-spot-h100","lookback":604800,"min_launches":5,"min_exposures":5,"max_age":300}
```

```sh
python spot_intelligence.py --db /var/lib/gryvia/capacity.sqlite3 history --request history.json
```

The report includes:
- Resolved post-instrumentation launch cohorts with verified ready or
  allocated-unusable outcomes; unresolved requests remain unknown.
- No-allocation closures (which might never have attempted a provider
  create) and late/not-admitted ready allocations separately. Neither is
  treated as a provider failure.
- Distinct observed ready allocations and those with authenticated
  interruption notices (including the Azure maintenance event types).
  Ordinary drains, expiration, disarm and termination are not notices.
- Ledger-observed usable interval GPU-seconds, clipped to the lookback
  and ending at the first drain/notice/termination or last healthy
  inventory observation. This is not an uptime SLA or continuously
  sampled utilization metric.

The historical risk index in basis points is the maximum of the rounded-up
unusable fraction among resolved launch cohorts and the observed notice
fraction among exposed allocations. These fractions describe observed
cohorts, not statistically independent samples, a calibrated future
interruption probability, or a provider SLA. Censored samples, varying
allocation durations, selection bias, unobserved events and incomplete
history all limit interpretation. Risk is unavailable until both minimum
cohort sizes and freshness requirements are met. Evidence is anchored to
the latest relevant lifecycle or verified inventory observation, never
to the current wall clock merely because the report was requested.

## Pricing and capacity quotes

Feed comparable, independently obtained provider quotes through a protected
operator telemetry channel. The worker does not query a cloud pricing API
or infer price from a bill, and will not accept quotes beyond the immutable
catalog maximum. Rates are integer microcurrency per whole GPU-second in
the same currency and units as the catalog. Available is the observed
whole-GPU gang-capacity estimate for that offer, not a provider guarantee
or a reservation. Example:

```json
{"offer":"aws-spot-h100","observed":1798880000,"rate":12,"available":8,"reference":"provider-quote-1"}
```

```sh
python spot_intelligence.py --db /var/lib/gryvia/capacity.sqlite3 quote --request quote.json
```

Use actual UTC seconds and comparable observations of the exact same region,
SKU and purchase type. Samples must be monotonic, nonfuture, at most one
hour old at ingestion, and are retained up to 256 per offer. Identical
latest replays are safe; same-time conflicts and out-of-order data fail.

The recommend action takes the same request fields as the ordinary burst
forecast, plus tenant, quote_max_age and min_samples (3–12). It starts
from the existing catalog placement, budget, sovereignty, quota, dataset,
lead-time and full-gang checks. It uses the latest up to 12 fresh quotes
only; computes observed median/max rates and minimum availability; and
projects adverse first-to-last trends to the planned ready-by timestamp.
The projection horizon cannot exceed the actual observed sample span.
Improving trends do not increase the conservative capacity floor or
reduce the upper price estimate.

Offers with insufficient evidence, insufficient projected capacity or
projected charge beyond the request limit are reported separately. The
remaining candidates are ranked by the larger of the catalog estimate and
the projected upper quote charge. The planner is **advisory only**: no
quote changes the contractual catalog rate, reserves a GPU, guarantees
availability, alters an existing intent or authorizes spending.

## Optional native standby signals

Once a standby source is armed, a trusted operator can explicitly opt
in to lifecycle-derived signals for its source offer:

```json
{"tenant":"alice","source":"training-hold","lookback":604800,"min_launches":5,"min_exposures":5,"max_age":30}
```

```sh
python spot_intelligence.py --db /var/lib/gryvia/capacity.sqlite3 enable --request intelligence.json
python spot_intelligence.py --db /var/lib/gryvia/capacity.sqlite3 tick
python standby.py --db /var/lib/gryvia/capacity.sqlite3 tick
```

Use the same max_age as the armed standby policy. Run intelligence tick periodically only for approved policies. An eligible
signal uses the historical evidence timestamp and a deterministic report
digest; it does not extend freshness by repeated evaluation or overwrite
a same/newer supervisor signal. A newer computed signal can supersede an
older manual signal after this opt-in. Standby still requires its existing
risk threshold, source identity, budget, offer allowlist, separate physical
capacity limits and independent verified recovery transfer. Disable the
standby policy to stop future allocation decisions.

The history aggregates across authorized operator-managed tenants; it is
not a tenant-facing endpoint. Keep reports, configuration and telemetry
within the protected admin boundary.

## Validation and limits

Unit tests exercise native transaction history, replay deduplication,
censoring/no-allocation classification, stale and insufficient history,
opt-in signal integration, quote conflicts, trend bounds and ranked
budget-constrained capacity recommendations. No actual provider prices,
cloud capacity, credential delivery or GPU hardware was queried or tested.
The score and forecast are conservative heuristics, not a trained or
validated statistical prediction model. Live provider quote collectors
and calibrated model evaluation remain separate work.

For read-only provider price collection and independently attested supply
joins, see [Cloud quotes](CLOUD_QUOTES.md).
