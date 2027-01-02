# Native cloud price discovery

CloudQuotes is an optional read-only procurement advisory for the existing
immutable [burst offer catalog](BURSTING.md). It collects observed USD
compute rates; it does not discover allocatable GPUs, provision instances,
change approved rates, or create reservations. The deployment must already
use USD as its common billing currency.

## Providers

| Source | Supported | Verification |
| --- | --- | --- |
| AWS EC2 | Linux/UNIX Spot instance price by zone | Exact instance type, GPU count, model, manufacturer and minimum memory from DescribeInstanceTypes; price from DescribeSpotPriceHistory |
| Azure Retail Prices | Consumption Linux VM hourly retail price; Spot or regular | Exact region, ARM SKU, meter ID, SKU name, product name and pricing model; no tiered rates |
| GCP Cloud Billing Catalog | OnDemand or Preemptible public list price | Exact configured SKU IDs, region, usage type, hourly unit and flat tier; sum configured quantities |

Provider documentation:
[AWS Spot history](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeSpotPriceHistory.html),
[Azure Retail Prices](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices),
[GCP SKU catalog](https://cloud.google.com/billing/docs/reference/rest/v1/services.skus/list).

AWS requires boto3 with read-only ec2:DescribeInstanceTypes and
ec2:DescribeSpotPriceHistory permissions in the target region. Azure's
public endpoint does not require credentials. GCP uses google-auth
application-default credentials with the cloud-billing.readonly scope.
No SDK is required to run the ledger or simulated tests. The collectors
bound response size/pagination, reject redirects on REST calls, reject
ambiguous or missing prices and never write to a cloud service.

## Protected operator configuration

Run from services/capacity with a deployment-owned SQLite database and
operator-only JSON files. Example AWS mapping (the IDs and logical region
must match an already approved offer; illustrative values, not live prices):

```json
{
  "offer": "h100-spot",
  "spec": {
    "provider": "aws",
    "region": "us",
    "sku": "H100",
    "memory": 80000,
    "spot": true,
    "gpu_count": 8,
    "currency": "USD",
    "cloud_region": "us-east-1",
    "zone": "us-east-1a",
    "instance": "p5.48xlarge",
    "gpu_model": "H100",
    "manufacturer": "NVIDIA"
  }
}
```

Azure mappings replace zone/model/manufacturer with instance (ARM SKU),
meter (meter ID), sku_name and product_name, pinned to the exact retail
Linux consumption VM meter. Operators must independently verify Azure GPU
shape and OS/license scope. GCP mappings instead specify service (Cloud
Billing service ID) and components (array of objects with sku, quantity
as a decimal string, and unit h or GiBy.h). Pin every required hourly
compute component, including host vCPU/memory and GPUs where separately
billed. For bundled machine prices use the complete machine SKU. Operators
must independently verify GCP GPU shape, component completeness, purchase
model and units. Public catalog metadata alone is not enough to derive VM
shape or capacity. The mapping is immutable; retire an offer and create a
new one to change it.

```sh
python cloud_quotes.py --db capacity.db pin --request pin.json
python cloud_quotes.py --db capacity.db sample --request sample.json
python cloud_quotes.py --db capacity.db refresh --request refresh.json
python cloud_quotes.py --db capacity.db catalog --request catalog.json
python cloud_quotes.py --db capacity.db rank --request request.json
python cloud_quotes.py --db capacity.db publish --request attestation.json
```

* sample.json: {"offer":"h100-spot"}. Schedule collection externally with
  non-overlapping runs; a failed collection preserves the previous sample
  until freshness expires. A successful fetch records retrieval time and
  provider effective time separately. AWS rejects price changes more than
  24 hours old; current Azure/GCP catalog prices may have older effective
  dates. The last 256 observations per offer are retained.
* refresh.json: {"limit":20} with optional after cursor. Collects a bounded
  worklist of active mapped offers; follow next_after until null. Individual
  provider failures are isolated and do not fabricate a price.
* catalog.json: {"max_age":300}. Shows approved and observed prices,
  freshness, source identity, configured shape and unknown availability.
* request.json: the existing burst forecast request, including tenant and
  optionally max_age. Starts with approved eligible offers; preserves
  tenant quota, region, dataset, accelerator, deadline and budget filters.
  Ranks by the larger of approved estimated cost and observed compute cost
  for whole billable instances (rounds the requested GPU gang up to whole
  machines). Missing/stale/over-budget observations are reported separately.
* attestation.json: offer, available, capacity_observed (Unix seconds),
  capacity_reference, optional max_age. The operator must independently
  verify supply for this exact mapped offer. For single-GPU instances only,
  a fresh price and independently attested capacity may be joined into
  [Spot intelligence](SPOT_INTELLIGENCE.md). The oldest evidence timestamp
  governs freshness; replays do not extend validity. Multi-GPU offers use
  whole-instance rank only, since the previous intelligence contract uses
  per-GPU estimates.

All rates are integer micro-USD per second, rounded upward. These are
public compute estimates, not negotiated or guaranteed bills. Storage,
network, software licenses, taxes, discounts and minimum billing intervals
are not modeled. Spot pricing is not a capacity guarantee. No live cloud
credentials or real GPUs are needed for offline tests; production
deployment requires provider-account validation and a separate supply
attestation process.

For independently attested supply forecasting and account quota constraints,
see [Cloud supply](CLOUD_SUPPLY.md).
