"""Default-deny inference ingress with explicit gateway identity labels."""
def network_policy(name, namespace):
    return {"apiVersion":"networking.k8s.io/v1","kind":"NetworkPolicy","metadata":{"name":name,"namespace":namespace},"spec":{"podSelector":{"matchLabels":{"app.kubernetes.io/name":name,"app.kubernetes.io/managed-by":"gryvia-inference"}},"policyTypes":["Ingress"],"ingress":[{"from":[{"podSelector":{"matchLabels":{"gryvia-inference-client":"true"}}}],"ports":[{"protocol":"TCP","port":8000}]}]}}
