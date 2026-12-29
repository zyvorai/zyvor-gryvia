# Job timeline and logs

The job page shows what happened to a job and lets you read each container's log. Both are scoped like every job
route: a tenant sees only jobs in its own namespaces, and another tenant's job, pod or log is `404 Not Found`.

## Timeline

`GET /api/jobs/{name}/timeline` returns `{name, namespace, phase, waiting, observedAt, items, notes}`, oldest first.
Each item has `stage`, `title`, `time` (or `null`), `detail`, `tone`, `source` and sometimes `object`.

| Stage | Read from |
|---|---|
| `submitted` | the job's creation time |
| `queued`, `admitted` | the `KueueAdmitted`, `NativeQueued` and `NativeAdmitted` conditions |
| `scheduled` | the `Scheduled` condition and each pod's `PodScheduled` condition |
| `started` | `status.startTime` and running containers |
| `restarted` | container restart counts and last exit, `status.retries`, `RecoveredFromNodeLoss` |
| `idle` | `status.idleHistory`, or the `IdleGPU` condition ([idle autostop](idle-autostop.md)) |
| `waiting` | what the job and its pods say holds it back now. The "why waiting" panel also checks nodes and quota |
| `event` | `Warning` events, plus `Scheduled`, `SuccessfulCreate`, `Preempted`, `Killing` and `FabricAwarePlacement` |
| `finished`, `failed`, `cancelled`, `preempted`, `rejected` | the phase and `status.completionTime` |

Limits: Kubernetes keeps events for a short time (one hour by default), and a condition keeps only its latest
transition, so an old job shows fewer steps. A step nobody recorded is not shown, and an entry without a recorded
time says so. At most 200 entries are returned; events are read for the first 20 pods.

## Logs

The page lets you pick a pod and container, choose how many of the last lines to show (up to 2000), and turn on
**Follow**, which reloads every 3 seconds while the tab is visible (it polls; it is not a stream). After a restart,
**Before the last restart** shows the previous instance of the container. Logs exist only while the pod does.

```
GET /api/jobs/{name}/logs?pod=&container=&previous=false&tail=200
GET /api/jobs/{name}/logs/download?pod=&container=&previous=false&tail=10000
```

The first returns JSON (`tail` 1 to 2000). The second returns a text file (`tail` 1 to 50000, at most 10 MiB; when the
byte limit is reached the newest lines are the ones missing, and the last line of the file says so). Control
characters other than tab are removed from both.

## Permissions

No new permission: the gateway already reads `pods` (`get`, `list`), `pods/log` (`get`) and `events` (`get`, `list`).
