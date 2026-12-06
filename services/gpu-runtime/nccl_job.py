"""Render a dedicated indexed NCCL validation Job with shared per-job credentials."""
import json
import argparse
from deployment import LABEL, IMAGE

def render(namespace,name,image,secret,world,deadline,count=1024):
    for v in (namespace,name,secret):
        if not isinstance(v,str) or not LABEL.fullmatch(v):
            raise ValueError("invalid identifier")
    if len(name)>45 or not isinstance(image,str) or not IMAGE.fullmatch(image):
        raise ValueError("invalid job name or image")
    if type(world) is not int or not 2<=world<=8 or type(deadline) is not int or not 30<=deadline<=1800:
        raise ValueError("invalid world or deadline")
    if type(count) is not int or not 1<=count<=16384:
        raise ValueError("invalid count")
    labels={"gryvia.io/nccl-job":name}
    env=[{"name":"NCCL_WORLD","value":str(world)},
         {"name":"NCCL_COUNT","value":str(count)},
         {"name":"NCCL_JOB","value":name},
         {"name":"NCCL_NAMESPACE","value":namespace},
         {"name":"NCCL_RANK","valueFrom":{"fieldRef":{"fieldPath":"metadata.annotations['batch.kubernetes.io/job-completion-index']"}}}]
    spec={"restartPolicy":"Never","automountServiceAccountToken":False,
          "subdomain":name,"securityContext":{"runAsNonRoot":True,"runAsUser":10001,"fsGroup":10001,"seccompProfile":{"type":"RuntimeDefault"}},
          "affinity":{"podAntiAffinity":{"requiredDuringSchedulingIgnoredDuringExecution":[{"labelSelector":{"matchLabels":labels},"topologyKey":"kubernetes.io/hostname"}]}},
          "containers":[{"name":"rank","image":image,"command":["python","/app/nccl_rank.py"],"env":env,
                         "securityContext":{"allowPrivilegeEscalation":False,"capabilities":{"drop":["ALL"]}},
                         "resources":{"requests":{"nvidia.com/gpu":"1","cpu":"1","memory":"1Gi"},"limits":{"nvidia.com/gpu":"1","cpu":"2","memory":"2Gi"}},
                         "volumeMounts":[{"name":"credentials","mountPath":"/rendezvous","readOnly":True}]}],
          "volumes":[{"name":"credentials","secret":{"secretName":secret,"defaultMode":288}}]}
    job={"apiVersion":"batch/v1","kind":"Job","metadata":{"name":name,"namespace":namespace},
         "spec":{"completionMode":"Indexed","completions":world,"parallelism":world,"backoffLimit":0,"activeDeadlineSeconds":deadline,
                 "template":{"metadata":{"labels":labels},"spec":spec}}}
    service={"apiVersion":"v1","kind":"Service","metadata":{"name":name,"namespace":namespace},"spec":{"clusterIP":"None","publishNotReadyAddresses":True,"selector":labels,"ports":[{"port":8443,"targetPort":8443}]}}
    policy={"apiVersion":"networking.k8s.io/v1","kind":"NetworkPolicy","metadata":{"name":name,"namespace":namespace},"spec":{"podSelector":{"matchLabels":labels},"policyTypes":["Ingress"],"ingress":[{"from":[{"podSelector":{"matchLabels":labels}}]}]}}
    return {"apiVersion":"v1","kind":"List","items":[service,policy,job]}

def main():
    p=argparse.ArgumentParser()
    for key in ("namespace","name","image","secret"): p.add_argument("--"+key,required=True)
    for key in ("world","deadline"): p.add_argument("--"+key,type=int,required=True)
    p.add_argument("--count",type=int,default=1024)
    print(json.dumps(render(**vars(p.parse_args())),indent=2))
if __name__=="__main__": main()
