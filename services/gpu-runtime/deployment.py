"""Render isolated, bounded worker Jobs for a trusted Kubernetes operator."""
import re
import json
import argparse

LABEL=re.compile(r"^[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?$")
IMAGE=re.compile(r"^[A-Za-z0-9._:/-]+@sha256:[a-f0-9]{64}$")
RESOURCE=re.compile(r"^(?:nvidia\.com/(?:gpu|mig-[a-z0-9.-]+)|amd\.com/gpu|gpu\.intel\.com/i915)$")

def render(namespace, lease, image, secret, resource, budget, ttl):
    for value in (namespace,lease,secret):
        if not isinstance(value,str) or not LABEL.fullmatch(value):
            raise ValueError("invalid Kubernetes identifier")
    if not isinstance(image,str) or not IMAGE.fullmatch(image):
        raise ValueError("digest-pinned operator-approved image required")
    if not isinstance(resource,str) or not RESOURCE.fullmatch(resource):
        raise ValueError("unsupported device resource")
    if type(budget) is not int or not 4<=budget<=2**40 or type(ttl) is not int or not 1<=ttl<=86400:
        raise ValueError("invalid lease limits")
    # The caller must verify that the selected resource represents a dedicated
    # physical GPU or MIG instance, not a time-sliced replica.
    if resource.startswith("gpu.intel"):
        raise ValueError("Intel execution backend not implemented")
    env=[{"name":"GRYVIA_DEVICE","value":"cuda:0"},
         {"name":"GRYVIA_BUFFER_BYTES","value":str(budget)},
         {"name":"GRYVIA_RUNTIME_TOKEN","valueFrom":{"secretKeyRef":{"name":secret,"key":"token"}}},
         {"name":"GRYVIA_TLS_CERT","value":"/tls/tls.crt"},
         {"name":"GRYVIA_TLS_KEY","value":"/tls/tls.key"},
         {"name":"GRYVIA_LEASE_SECONDS","value":str(ttl)},
         {"name":"HOME","value":"/tmp"}]
    return {"apiVersion":"batch/v1","kind":"Job","metadata":{"namespace":namespace,"name":lease},
            "spec":{"backoffLimit":0,"activeDeadlineSeconds":ttl,"ttlSecondsAfterFinished":300,
                    "template":{"metadata":{"labels":{"app.kubernetes.io/name":"gryvia-gpu-runtime","gryvia.io/lease":lease}},
                    "spec":{"restartPolicy":"Never","automountServiceAccountToken":False,
                            "securityContext":{"runAsNonRoot":True,"runAsUser":10001,"runAsGroup":10001,"fsGroup":10001,"seccompProfile":{"type":"RuntimeDefault"}},
                            "containers":[{"name":"runtime","image":image,"command":["python","/app/server.py"],"env":env,
                                           "securityContext":{"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,"capabilities":{"drop":["ALL"]}},
                                           "resources":{"requests":{resource:"1","cpu":"1","memory":"1Gi"},"limits":{resource:"1","cpu":"2","memory":"4Gi"}},
                                           "volumeMounts":[{"name":"tls","mountPath":"/tls","readOnly":True},{"name":"tmp","mountPath":"/tmp"}]}],
                            "volumes":[{"name":"tls","secret":{"secretName":secret,"defaultMode":288,"items":[{"key":"tls.crt","path":"tls.crt"},{"key":"tls.key","path":"tls.key"}]}},{"name":"tmp","emptyDir":{"sizeLimit":"1Gi"}}]}}}}

def main():
    p=argparse.ArgumentParser()
    for name in ("namespace","lease","image","secret","resource"):
        p.add_argument("--"+name,required=True)
    p.add_argument("--budget",type=int,required=True)
    p.add_argument("--ttl",type=int,required=True)
    print(json.dumps(render(**vars(p.parse_args())),indent=2))

if __name__=="__main__":
    main()
