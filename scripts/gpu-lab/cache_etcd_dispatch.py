"""Claim, execute, and fence publication of a bounded inference result."""
def dispatch(fenced,tenant,request,execute,ttl=30):
    claim=fenced.acquire(tenant,request,ttl)
    if claim is None:return {"status":"busy"}
    token,lease,revision=claim
    try:
        result=execute(revision)
        if not fenced.commit(tenant,request,token,revision,result):return {"status":"lost_ownership"}
        return {"status":"committed","revision":revision}
    finally:
        lease.revoke()
