"""Render namespace-scoped GPU inference workloads from trusted operator configuration."""
import re

def render(name, namespace, model, image, engine="vllm", gpus=1, replicas=1):
    for value in (name, namespace):
        if not isinstance(value,str) or len(value)>63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?",value):
            raise ValueError("invalid Kubernetes name")
    if type(gpus) is not int or not 1<=gpus<=64 or type(replicas) is not int or not 0<=replicas<=100:
        raise ValueError("invalid capacity")
    if not isinstance(model,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,255}",model) or ".." in model.split("/"):
        raise ValueError("invalid model")
    if not isinstance(image,str) or not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}",image):
        raise ValueError("digest-pinned engine image required")
    commands={"vllm":["vllm","serve",model,"--host","0.0.0.0","--port","8000","--tensor-parallel-size",str(gpus)],"sglang":["python3","-m","sglang.launch_server","--model-path",model,"--host","0.0.0.0","--port","8000","--tp",str(gpus)]}
    if engine not in commands:
        raise ValueError("unsupported engine")
    labels={"app.kubernetes.io/name":name,"app.kubernetes.io/managed-by":"gryvia-inference"}
    metadata={"name":name,"namespace":namespace,"labels":labels}
    probe={"httpGet":{"path":"/health","port":8000},"periodSeconds":10}
    container={"name":"engine","image":image,"command":commands[engine],"ports":[{"containerPort":8000}],"resources":{"requests":{"nvidia.com/gpu":gpus},"limits":{"nvidia.com/gpu":gpus}},"startupProbe":{**probe,"failureThreshold":180},"readinessProbe":probe,"securityContext":{"allowPrivilegeEscalation":False,"capabilities":{"drop":["ALL"]}},"env":[{"name":"HF_HOME","value":"/cache"}],"volumeMounts":[{"name":"cache","mountPath":"/cache"},{"name":"shm","mountPath":"/dev/shm"}]}
    pod={"automountServiceAccountToken":False,"securityContext":{"runAsNonRoot":True,"runAsUser":1000,"runAsGroup":1000,"fsGroup":1000,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[container],"volumes":[{"name":"cache","emptyDir":{}},{"name":"shm","emptyDir":{"medium":"Memory","sizeLimit":"8Gi"}}]}
    deployment={"apiVersion":"apps/v1","kind":"Deployment","metadata":metadata,"spec":{"replicas":replicas,"strategy":{"type":"Recreate"},"selector":{"matchLabels":labels},"template":{"metadata":{"labels":labels},"spec":pod}}}
    service={"apiVersion":"v1","kind":"Service","metadata":metadata,"spec":{"type":"ClusterIP","selector":labels,"ports":[{"port":8000,"targetPort":8000}]}}
    return deployment,service
