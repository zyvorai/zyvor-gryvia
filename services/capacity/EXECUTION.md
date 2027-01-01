# Reservation-backed Kubernetes execution

This optional local executor implements Kubernetes REST submission and
reconciliation for the single-node Job bindings from [RECONCILIATION.md](RECONCILIATION.md).
It is not an admission webhook or replacement for the ai-operator. Do not
run it alongside another dispatcher for the same bindings.

## Configure

Use the same protected local SQLite database as the capacity service.
Configure one explicitly trusted API origin per cluster with an HTTPS
certificate authority, token file and namespace allowlist:

```json
{
  "local": {
    "server": "https://kubernetes.example.internal:6443",
    "ca_file": "/etc/gryvia/local-ca.pem",
    "token_file": "/etc/gryvia/local-token",
    "namespaces": ["alice-jobs"],
    "timeout": 10
  }
}
```

These are example paths, not credentials. The adapter validates TLS, blocks
redirects, disables HTTP proxies, reloads the token for every request,
and limits execution to configured namespaces. Use restricted, dedicated
tenant namespaces that cannot be modified by untrusted users. Give the
executor only Job get/create/delete and Pod list access in those namespaces.
The enclosing deployment must separately enforce Pod Security, trusted
hostname/node identity, dedicated GPU ownership, network policy, and
scheduler admission. Do not share the worker's service-account credential
with tenant jobs.

## Opt in and run

Register the trusted node and namespace mapping, hold the accelerator
capacity, and prepare the digest-pinned Job via the existing admin API.
Preparation **alone does not authorize this worker to execute**. Explicitly
enroll the binding on the trusted local host:

```sh
python kube_executor.py --db /var/lib/gryvia/capacity.sqlite3 enroll alice reservation-123
python kube_executor.py --db /var/lib/gryvia/capacity.sqlite3 run --config /etc/gryvia/kube.json
python kube_executor.py --db /var/lib/gryvia/capacity.sqlite3 status
```

Use run --once to process one reconciliation pass. Start only one worker
per database/cluster in production; atomic local create claims protect
against duplicate POSTs, not distributed exactly-once side effects.
The status command omits commands, images and credentials.

## Reconciliation and failure handling

- Before first POST, retrieve by deterministic name, validate active hold,
  node and namespace, fresh pool observation, required datasets and fence.
  Refuse to adopt a Job that already existed before a create attempt.
- Persist the exact manifest and claim **before** submitting. The worker
  never sends another create POST for that binding, even if the response
  is lost, the worker restarts, or the Job is subsequently deleted.
- Reconcile a lost response by GET, verifying name, namespace, fingerprint,
  absolute deadline annotation, UID when known, and execution-critical
  Job/Pod/container fields. Unexpected injected containers, volumes,
  arguments or privileges fail verification. This intentionally rejects
  clusters whose admission mutation conflicts with the restrictive template.
- Record verified submission and completion receipts. Terminal Job
  conditions are insufficient on their own: list owner-UID Pods, including
  paginated results, and confirm none remain active. A known Job that
  disappears is similarly reconciled via the owned Pod list. The hold is
  never released early.
- At the next reconciliation after an absolute reservation deadline, pool
  fence or explicitly unready pool, request foreground deletion with a
  Kubernetes **UID precondition**. Never force-delete or target an unknown
  identity. Continue checking until the known Job and active owned Pods
  are gone. A stale collector observation blocks initial create but alone
  does not kill a running Job.
- A create with no confirmed identity remains in awaiting-identity.
  Never reset the attempt or reuse the reservation ID based solely on a
  timeout or GET 404: an in-flight create might complete later. Alert an
  operator to resolve the uncertain allocation in the cluster. The worker
  cannot automatically decide whether an unobserved request was accepted.

## Safety and known limits

This is a bounded, polling reconciliation client, not an atomic transaction
across SQLite and Kubernetes. A reservation may expire or be fenced after
the last local check but before a network request completes. The worker
will stop a subsequently verified Job, but an independent admission and
deadline controller is required for a strict wall-clock execution guarantee
during network partition or worker outage. Kubernetes relative Job deadlines
alone do not provide this guarantee. Polling delay, API errors, spec mutation,
identity conflicts and unavailable credentials may delay cleanup; alert on
non-running/non-finished statuses. If the Job's identity or critical spec
cannot be verified, the worker refuses destructive action and requires
operator intervention.

Fencing or unready inventory can trigger termination before hold expiration:
this implementation does not automatically checkpoint or restore training.
Enroll only Jobs for which that stop policy is acceptable. It does not
override the existing checkpoint-aware AI operator, automatically fail over
to another cluster, provide cloud SDK integrations, or ensure no external
workload bypasses the ledger. The cluster must prevent untrusted writes,
orphaned Pods and independent dispatch of reserved workloads.

The tests use a simulated Kubernetes API and mock REST operations.
No real cluster, cloud account or physical GPU was accessed.
