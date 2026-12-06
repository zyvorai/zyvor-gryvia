"""Single-target Kubernetes scaling reconciliation."""
from cache_autoscale import recommend
def reconcile(api,namespace,name,metrics,*,slots,minimum=1,maximum=64,elapsed=60,cooldown=60):
    scale=api.read_namespaced_deployment_scale(name,namespace)
    current=scale.spec.replicas
    desired=recommend(queued=metrics["queued"],active=metrics["active"],current=current,slots=slots,minimum=minimum,maximum=maximum,elapsed=elapsed,cooldown=cooldown)
    if desired!=current:
        api.patch_namespaced_deployment_scale(name,namespace,{"metadata":{"resourceVersion":scale.metadata.resource_version},"spec":{"replicas":desired}})
    return {"previous":current,"desired":desired,"changed":current!=desired}
