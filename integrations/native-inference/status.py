"""Summarize observed Kubernetes Deployment rollout state without assuming readiness."""
def rollout(deployment):
    metadata=deployment.get("metadata",{})
    spec=deployment.get("spec",{})
    status=deployment.get("status",{})
    desired=spec.get("replicas",1)
    generation=metadata.get("generation")
    observed=status.get("observedGeneration")
    ready=status.get("readyReplicas",0)
    updated=status.get("updatedReplicas",0)
    available=status.get("availableReplicas",0)
    if generation is None or observed is None or observed<generation:
        phase="Pending"
    elif any(c.get("type")=="Progressing" and c.get("status")=="False" and c.get("reason")=="ProgressDeadlineExceeded" for c in status.get("conditions",[])):
        phase="Degraded"
    elif desired==0 and status.get("replicas",0)==0:
        phase="Stopped"
    elif desired>0 and ready==updated==available==desired and status.get("replicas",0)==desired:
        phase="Ready"
    else:
        phase="Progressing"
    return {"phase":phase,"desired":desired,"ready":ready,"updated":updated,"available":available,"observedGeneration":observed}
