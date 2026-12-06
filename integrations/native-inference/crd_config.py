"""Convert an administrator-managed InferenceWorkload into renderer input."""
from render import render

def config_from_resource(resource, namespace):
    if resource.get("apiVersion")!="inference.gryvia.io/v1alpha1" or resource.get("kind")!="InferenceWorkload":
        raise ValueError("unexpected resource kind")
    meta=resource["metadata"]
    if meta["namespace"]!=namespace or meta.get("deletionTimestamp"):
        raise ValueError("resource outside scope or deleting")
    spec=resource["spec"]
    if set(spec)-{"model","image","engine","gpus","replicas"}:
        raise ValueError("unknown configuration field")
    config={"name":meta["name"],"namespace":namespace,**spec}
    render(**config)
    return config

def owned(resource, obj):
    """Attach garbage-collection ownership; caller must check existing object ownership."""
    meta=resource["metadata"]
    if obj["metadata"]["namespace"]!=meta["namespace"]:
        raise ValueError("cross-namespace ownership")
    obj["metadata"]["ownerReferences"]=[{"apiVersion":resource["apiVersion"],"kind":resource["kind"],"name":meta["name"],"uid":meta["uid"],"controller":True,"blockOwnerDeletion":False}]
    return obj
