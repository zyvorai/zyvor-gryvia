"""Explicitly authorized Kubernetes eviction respecting PodDisruptionBudgets."""
def evict(api,namespace,name,uid,*,approved=False):
    if approved is not True:raise PermissionError("eviction approval required")
    if not all(isinstance(x,str) and x for x in (namespace,name,uid)):raise ValueError("missing identity")
    body={"apiVersion":"policy/v1","kind":"Eviction","metadata":{"name":name,"namespace":namespace},"deleteOptions":{"preconditions":{"uid":uid}}}
    return api.create_namespaced_pod_eviction(name,namespace,body)
