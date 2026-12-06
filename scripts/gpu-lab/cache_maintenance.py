"""Conservative maintenance admission."""
def allowed(node):
    reasons=[]
    for k in ("cordoned","drained","approved"):
        if node.get(k) is not True:reasons.append(k)
    for k in ("active_jobs","active_gpu_contexts"):
        if type(node.get(k)) is not int or node[k]!=0:reasons.append(k)
    return {"allowed":not reasons,"blockers":reasons}
