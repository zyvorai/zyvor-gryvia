# Notifications

Tells users when a job or workflow starts, finishes or fails, when a running AI job is about to be reclaimed as idle,
and when a budget crosses one of its alert thresholds. Two channels: a list in the dashboard, and optionally one
webhook (Slack-compatible). Both are off by default.

For webhooks that a tenant manages for its own jobs, see [job hooks](job-hooks.md).

## Events

| Event | When |
| --- | --- |
| `job.started` | A `GryviaAIJob` or `GryviaWorkflow` is `Running` |
| `job.finished` / `job.failed` | It is `Succeeded` / `Failed` |
| `job.idle` | A running AI job has the idle warning (`IdleGPU` = `IdleWarning`) or its idle timeout is counting down (`IdleTimeoutActive` = `GPUIdle`), see [idle autostop](idle-autostop.md) |
| `budget.threshold` | A `GryviaBudget` records an alert for a threshold in `spec.alerts` |

## Dashboard list

```bash
helm upgrade gryvia ./helm/gryvia -n gryvia-system --reuse-values --set notifications.enabled=true
```

The **Notifications** page and `GET /api/notifications` show the newest events. Tenants see only the jobs in their
namespaces and their own budgets. Nothing is stored: the list is read from the objects' current status, so deleting a
job removes its events, and a retried job shows its latest run. There is no read/unread state.

## Webhook

One receiver for the whole platform, configured by an administrator. It gets the events of every tenant.

Put the URL in a Secret in the release namespace and name it in the values. For Slack, use an incoming webhook URL.

```bash
kubectl -n gryvia-system create secret generic gryvia-notifications \
  --from-file=url=./webhook-url.txt        # a file, so the URL stays out of the shell history
helm upgrade gryvia ./helm/gryvia -n gryvia-system --reuse-values \
  --set notifications.enabled=true --set notifications.webhookSecretName=gryvia-notifications
```

| Secret key | Meaning |
| --- | --- |
| `url` | Required. `https://` only |
| `format` | `slack` (default): `{"text": "[Gryvia] Job team-a/train failed"}`. `gryvia`: JSON with `type`, `severity`, `kind`, `namespace`, `name`, `message`, `time` |
| `signingKey` | Optional. Signs each body like [job hooks](job-hooks.md#the-request) |

Messages carry names and the event, not job status messages or output.

The ai-operator sends them. It tries three times (30 and 60 seconds apart). Delivery is at least once; receivers can
deduplicate on `X-Gryvia-Delivery`. What happened before the Secret was created is not sent. A job that passes through
`Running` faster than the operator sees it gets no `job.started`.

The URL is read from the Secret when something is to be sent. It is not logged, written to objects or returned by any
API. Anyone who can read Secrets in the release namespace can read it.

### Receivers that are refused

The operator will not send to `http://`, to single-label names, to `*.local`, `*.internal`, `*.svc` or
`*.cluster.local`, or to any address that is loopback, private, CGNAT, link-local (cloud metadata), multicast or
reserved. The check is made on the address actually dialed, redirects are not followed, and no proxy is used.
`aiOperator.jobHooks.allowedCIDRs` does not apply here. A cluster whose pods or services use public address ranges is
not covered by these checks.

## What is verified

GitHub CI ran the unit tests on GitHub-hosted runners, and they passed:

- ai-operator (`go test -race`): event derivation for failed jobs, idle warnings and budget alerts, sending once, the
  retry limit, no backfill, refused URLs, the blocked address ranges, and delivery to a local TLS receiver with a
  redirect that is not followed.
- API gateway (`pytest`): off by default, newest first for an administrator, and tenant scoping of jobs and budgets.
- Dashboard: lint and build only. CI does not run the web unit tests, so the Notifications page test has not run.

Not verified: CI does not render the chart with `notifications.enabled` or `webhookSecretName` set, and nothing has
been tried against a cluster or a real receiver (including Slack). The `gryvia` body format has no test.
