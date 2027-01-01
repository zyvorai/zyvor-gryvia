# Native AWS EC2 GPU burst adapter

This optional adapter implements EC2 API launch, discovery, instance status and
termination through boto3. Use it with the existing burst worker and a
trusted external Kubernetes readiness/drain probe.

## Installation and configuration

Install boto3 in the worker environment using your approved dependency
policy. Configure AWS credentials through the normal SDK credential chain
(prefer a scoped IAM role). Do not embed credentials in JSON, command
arguments or the database. The adapter checks the STS account and EC2 region.
Use one durable, backed-up journal shared by all invocations of this adapter;
never delete it or change region/subnet/config while an intent is unresolved.
This implementation maps one AWS account and region per configured adapter.

Example protected config (IDs/type/count/rates are **placeholders**, not
verified usable instance offerings or current prices):

```json
{
  "account": "123456789012",
  "aws_region": "eu-west-1",
  "region": "eu",
  "cluster": "aws-cluster",
  "probe_argv": ["/opt/gryvia/bin/cluster-probe"],
  "offers": {
    "h100-offer": {
      "image": "ami-12345678",
      "subnet": "subnet-12345678",
      "security_groups": ["sg-12345678"],
      "instance_type": "p5.48xlarge",
      "sku": "H100",
      "gpu_name": "H100",
      "count": 8,
      "memory": 80000,
      "max_rate": 100,
      "spot": false
    }
  }
}
```

Use a prebuilt trusted AMI with the required device plugin and secure node
bootstrap, a dedicated private subnet and restricted security groups.
An optional instance_profile names an approved instance role. The adapter
requests no public IPv4, IMDSv2, one instance, and command-token tags on
the instance and volumes. Verify your AMI's volume deletion behavior,
IPv6 exposure, network policies and IAM settings separately.
For spot, explicitly set spot=true and spot_max_price to a validated
USD-per-instance-hour decimal string reflecting your approved ceiling.
The ledger rate is in deployment-wide microcurrency/GPU-second; it is
not automatically converted to AWS USD prices. The adapter checks catalog
limits, not actual billing or a hard cloud-wide spending cap.

Configure the burst worker's executable mapping, e.g.:

```json
{
  "aws": ["/usr/bin/python3", "/opt/gryvia/services/capacity/aws_adapter.py",
          "--config", "/etc/gryvia/aws.json", "--journal", "/var/lib/gryvia/aws.sqlite3"]
}
```

Restrict IAM to approved images, instance types, subnet, groups, associated
role and tagged resources for RunInstances/CreateTags/TerminateInstances;
read-only DescribeInstances, DescribeInstanceTypes, DescribeInstanceStatus,
and STS identity checks are also needed. Validate policies in staging.

## Launch and reconciliation

Only an exact whole NVIDIA GPU instance shape is supported. The adapter
verifies DescribeInstanceTypes GPU name, manufacturer, count and device
memory before launch. It does not split a gang over multiple instances,
partition MIG devices or automatically choose an instance type.

A durable one-shot launch claim records the immutable AWS account, actual
region, pinned subnet and exact parameters before RunInstances. The stable
64-character command hash is the EC2 ClientToken and ownership tag.
EC2 RunInstances has regional/zonal idempotency semantics, so the adapter
never changes the pinned subnet or region for an existing command.
An uncertain response is resolved through paginated DescribeInstances
using both token and command tag. An empty or eventually consistent lookup
after a create attempt is never accepted as proof of absence, and the adapter
does not launch again. An expired never-attempted command is atomically closed.
This favors avoiding duplicate spend over automatic retry of rejected or
ambiguous creates, including a crash between journal claim and network call.
Operators must reconcile unresolved claims using provider records; never
delete the journal to force a retry.

EC2 running state and instance/system status checks are necessary but
insufficient. The configured external executable receives the command,
EC2 identity, expected cluster/pool and probe_action=inventory. It must
attest actual device-plugin inventory, exclusive capacity, ready scheduler
node, exact GPU shape, all catalog datasets and a fresh observation using
the existing ready response contract. An unready or contradictory receipt
never publishes capacity. Use probe_action=drain to confirm checkpointing,
source workload absence and no pending submissions. Only the ledger's
terminate command permits TerminateInstances, after drain and reservation
checks. Termination is confirmed only by observed terminated state for the
owned instance. A disappeared listing stays unresolved rather than being
assumed terminated; inspect the provider and reconcile manually if necessary.

## Inventory refresh and interruption events

Run the same adapter periodically with --scan --capacity-db PATH, in addition
to the provisioning worker (the journal and AWS config remain identical).
It rechecks ready pools, publishes fresh inventory only when the external
probe independently verifies it, and fences explicitly stopped, terminating
or unusable allocations. Missing/ambiguous observations do not refresh
capacity; stale inventory blocks new admissions.

For a trusted EventBridge consumer, pass one authenticated EC2 Spot Instance
Interruption Warning event as JSON stdin using --event --capacity-db PATH.
The adapter validates source, account, region, timestamp, action, and the
managed instance's journal and ledger identity before fencing the pool and
starting drain. This is not an EventBridge subscription, public webhook or
signature verifier: the caller must authenticate event delivery and restrict
who can invoke the local process. Do not infer an exact interruption deadline
from that event. Spot termination can happen before checkpointing completes.

API reference:
- https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_RunInstances.html
- https://docs.aws.amazon.com/ec2/latest/devguide/ec2-api-idempotency.html
- https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/spot-instance-termination-notices.html

## Validation and limits

Unit tests simulate EC2 calls, SDK response shapes, readiness receipts,
concurrent launch claims, lost responses, scope validation, spot warnings,
drain, termination and ready-pool refresh. No actual AWS credentials,
cloud resources, SDK installation, Kubernetes nodes or GPU hardware were
used. The probe is an external integration, not shipped as an actual
Kubernetes inventory collector. Azure and GCP adapters remain pending.
