# Coordinated multi-node GPU capacity reservation

This optional administrator-only controller extends [Procurement](PROCUREMENT.md)
with homogeneous multi-node gangs on one approved AWS or GCP offer
and one target Kubernetes cluster. It creates one normal durable burst
intent per VM. Existing adapters and workers create, verify, reconcile,
checkpoint/drain and terminate each instance. Azure is intentionally not
enabled for repeated-offer gangs: its current adapter binds a dedicated
NIC to each offer, and repeating that mapping is unsafe.

The controller atomically commits the complete gang's estimated charge,
tenant GPU headroom and all member intents in a single shared SQLite
transaction. It checks fresh provider price, supply forecast, pending
allocation commitments, shared mapped account quota, offer cap, tenant
policy, dataset locality, provisioning lead time and explicit procurement
limits. Gang and single-VM procurement count toward the same cumulative
estimated budget and concurrent GPU limit. Separate databases/accounts
are not coordinated; external quota reservation is not implied.

## Operation

Configure approved offers, [Cloud quotes](CLOUD_QUOTES.md), [Cloud supply](CLOUD_SUPPLY.md),
procurement limits, adapter routes and a namespace mapping for the target
cluster. The requested total GPUs must equal nodes times the exact
single-instance GPU shape. Configure the provider appropriately for
same-cluster network/fabric connectivity; this ledger does not construct
an RDMA fabric or establish actual network performance.

```sh
python gangs.py --db capacity.db create --request create.json
python gangs.py --db capacity.db topology --request topology.json
python gangs.py --db capacity.db tick --request status.json
python gangs.py --db capacity.db reconcile --request reconcile.json
python gangs.py --db capacity.db status --request status.json
python gangs.py --db capacity.db cancel --request status.json
```

* create.json: tenant, gang (immutable ID), offer, cluster, nodes (2–64),
  request (normal burst request, full gang count), optional max_age
  (300 seconds), min_samples (3), launch_window (30 seconds). Retries
  of the same creation request return the existing group.
* topology.json: tenant, gang, observed (Unix timestamp), members (list
  of the exact immutable provider IDs of every ready node), reference.
  This is a trusted operator/fabric supervisor attestation of topology,
  not a self-reported readiness flag or proof inferred from a region.
  It must reference every member and be no more than 30 seconds old
  at admission.
* status.json: tenant, gang. Reconcile all active gangs periodically
  using reconcile.json with optional limit (100) and after ([tenant, ID])
  cursor, following next_after until null. Run the burst worker as well.

All member pools are dedicated to the gang and cannot be used by
ordinary federation forecasting or reservation, even when the group
has been admitted. During provisioning they also cannot prepare a workload.
Only after all members are ready in the specified cluster, distinct
immutable node/provider identities are verified, inventory/datasets are
fresh, topology evidence is present, and quota and budget are rechecked,
does the controller insert every member hold in a single transaction.
This transitions the gang to reserved. The returned hold IDs may be used
through the existing single-node workload binding path. Admission checks
each sibling's current inventory and fences. This is atomic **capacity**
reservation, not atomic multi-Pod scheduling, MPI/NCCL launch or an
all-or-nothing Kubernetes distributed Job submission. Operators need a
gang-aware workload dispatcher and storage/network orchestration.

Any failed member, incompatible cluster, retirement, expired admission
deadline, interruption or cancellation transitions to aborting, revokes
new-create authorization and fences/drains the already-ready siblings.
A newer quote/quota/supply observation revokes fresh creates rather than
reusing an old decision. Unknown pending operations remain pending for
the existing worker to reconcile; a timeout is not an absence receipt.
Late allocations are fenced. Unstarted member holds are cancelled
together; started holds remain until expiration and verified drain.
The group closes only after every member is failed (confirmed no
allocation) or terminated (confirmed absent). Estimated charges are never
automatically refunded. Individual member cancellation, single-hold
standby, and single-hold checkpoint recovery are disallowed; coordinated
gang workload recovery remains a separate future feature.

## Orphan inventory

```sh
python orphan_inventory.py --db capacity.db --request aws-scope.json
```

aws-scope.json: account, region, optional max_pages (100). Uses boto3
and read-only STS GetCallerIdentity / EC2 DescribeInstances permissions.
Scans managed tagged EC2 instances in the pinned account/region and
compares client-token/tag identities with a snapshot of locally recorded
intents and the optional adapter journal. Reports untracked candidates,
journal/intent gaps, conflicts, terminal intents with visible resources,
ambiguous creates and attempted but unobserved journal entries. The adapter
journal may reside in a different database; missing local state is only
a review signal, not proof of an orphan. DescribeInstances is eventually
consistent; inventory is read-only and cannot mark allocation absence,
adopt resources or delete anything. See
[AWS DescribeInstances](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeInstances.html)
and [eventual consistency](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/eventual-consistency.html).
Azure and GCP account-wide orphan scans are not implemented here.

Tests run locally with SQLite and simulated provider data. Physical
multi-node cluster provisioning, fabric attestation, cloud scans and
distributed workloads require live environment validation.
