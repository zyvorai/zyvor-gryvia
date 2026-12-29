# Demo data (no GPUs required)

`demo.yaml` creates **fake** GPU nodes, a team quota and a few workloads so the dashboard is populated on a
cluster without GPUs (for example kind). The nodes are declarations only: nothing schedules real GPU work, and
the metrics you see are illustrative. Do not apply this on a production cluster.

The two GPU nodes are annotated `gryvia.io/simulated: "true"`, so the gpu-operator reports them `Ready` although no
Kubernetes node has their names. This needs a gpu-operator image that knows the annotation; with an older published
image they show `Failed` and the dashboard shows 0 available GPUs.

```bash
kubectl apply -f examples/demo/demo.yaml
```

Remove it with `kubectl delete -f examples/demo/demo.yaml`.
