# Regional GPU supply and quota intelligence

The optional administrator-only supply ledger complements
[Cloud quotes](CLOUD_QUOTES.md). Quota is a permission ceiling, a marketed
SKU means a product is listed, and independently attested free instance
supply is separate evidence. None is a guaranteed allocation. The module
does not launch, reserve, terminate or move workloads.

## Read-only collectors

* AWS: exact account identity via STS, zonal instance type offerings,
  applied EC2 Service Quotas and recent CloudWatch AWS/Usage maximums
  where the quota publishes a usage metric. Missing usage remains unknown.
  CloudWatch points are delayed observations (recent complete minute
  windows), not real-time usage.
* Azure: subscription and location Compute Usage API, exact pinned
  quota counters and pagination. No physical capacity assertion.
* GCP: regional Compute Engine and global project allocation quotas,
  exact pinned metrics. No physical capacity assertion.

API references: [AWS Service Quotas](https://docs.aws.amazon.com/servicequotas/2019-06-24/apireference/API_GetServiceQuota.html),
[EC2 instance type offerings](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeInstanceTypeOfferings.html),
[Azure Compute usage](https://learn.microsoft.com/en-us/rest/api/compute/usage/list),
[GCP Compute allocation quotas](https://cloud.google.com/compute/resource-usage).

Use least-privilege read-only credentials, scoped to the account/project
actually used by the provisioning adapter. AWS requires boto3 and permissions
for STS GetCallerIdentity, EC2 DescribeInstanceTypeOfferings, Service Quotas
GetServiceQuota and CloudWatch GetMetricStatistics. Azure requires
azure-identity and Compute usages read permission. GCP requires google-auth
and Compute region/project get permission. All SDK imports are optional.

## Configuration

Create an immutable approved burst offer and price mapping first. Supply
configuration pins the same provider, cloud region, GPU count and purchase
model (AWS also pins instance type and zone). Azure/GCP supply attestations
must cover the configured exact instance shape within the pinned region.
Example for an illustrative Azure offer (metric identifiers and quantities
are examples, not authoritative for any SKU):

```json
{
  "offer": "azure-h100",
  "spec": {
    "provider": "azure",
    "account": "12345678-1234-1234-1234-123456789012",
    "cloud_region": "eastus",
    "gpu_count": 4,
    "spot": false,
    "quotas": [
      {"scope":"region","metric":"cores","per_instance":32},
      {"scope":"region","metric":"exampleGPUFamily","per_instance":32}
    ]
  }
}
```

Operators must verify every applicable constraint, metric, purchasing
model, units per whole billable instance and account identity against
their cloud configuration, including family, total vCPU, GPU, Spot,
instance, disk or network quotas as applicable. For GCP specify applicable
regional and global constraints; AWS quota metric must be the actual EC2
quota code. Missing data is not converted to zero utilization; even a
complete set of configured metrics is not proof of all provider limits.
A mapping is immutable; retire and replace the offer to change it.

## Workflow

Use protected operator JSON files and the same local ledger database as
the capacity service. No direct tenant API or automatic procurement is
enabled.

```sh
python cloud_supply.py --db capacity.db pin --request pin.json
python cloud_supply.py --db capacity.db sample --request sample.json
python cloud_supply.py --db capacity.db refresh --request refresh.json
python cloud_supply.py --db capacity.db attest --request supply.json
python cloud_supply.py --db capacity.db forecast --request forecast.json
python cloud_supply.py --db capacity.db failover --request failover.json
```

* sample: {"offer":"azure-h100"}. Refresh periodically using external
  scheduling; refresh accepts limit (default 20) and optional after cursor
  and returns next_after until complete. Isolated provider errors do not
  fabricate values or refresh old observations.
* attest: offer, observed (Unix seconds), instances (whole instances),
  reference. Only an independently verified exact-offer supply signal
  from a trusted operator/reservation system may be used. Do not feed price
  listings, advertised shapes, quota headroom or unverified capacity claims
  into this command.
* forecast: offer, optional max_age (default 300 seconds), horizon
  (default 30 seconds), min_samples (default 3). Uses the freshest quota
  snapshot and recent supply samples. Headroom is the minimum across
  pinned quota constraints after whole-instance rounding. For supply,
  the lowest recent observation is reduced by an adverse endpoint trend
  projected only within the sample span; favorable trends never increase
  the estimate. The forecast is bounded by quota headroom and the
  approved offer cap. Missing/stale data, long projection windows and
  unmarketed AWS SKUs fail closed. This is a conservative heuristic, not
  a calibrated probability or a guarantee of future headroom.
* failover: existing burst forecast request, tenant, primary offer,
  optional max_age/min_samples, diversity (region, provider, or either).
  The primary may be retired. Region diversity uses the approved logical
  regions; administrators must map those to distinct failure domains.
  Prior eligibility, budget, pricing freshness, quotas, datasets and
  deadlines still apply. Every fallback must fit a full gang of whole
  instances in the projected supply at its provisioning lead time.
  Candidates rank by conservative cost, then remaining forecast capacity.
  Unknown/stale/shortage/insufficient-diversity candidates are reported.
  Existing local placement rules still take precedence. Shared cloud
  quotas are not allocated or reserved by this advisory; alternatives
  are mutually exclusive, not a combined multi-offer allocation.

The ledger retains the latest 256 observations per offer and evidence
type. Replay of an identical observation is idempotent; conflicting or
older observations are rejected. Provider responses are validated in
offline tests; a live provider account, authenticated capacity evidence
and operational monitoring still need deployment-specific validation.

For explicitly armed, estimate-budgeted execution of full-gang supply-backed
choices using the existing burst worker, see [Procurement](PROCUREMENT.md).
