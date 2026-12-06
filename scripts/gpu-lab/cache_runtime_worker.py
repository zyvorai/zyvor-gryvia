"""Runtime-neutral decode handoff worker with retryable failures."""
from cache_handoff import restore
def decode_once(coordinator,tenant,request,transport,model,layout,consume,*,max_bytes=256*1024*1024):
    lease,spec=coordinator.claim(tenant,request)
    try:
        blocks=restore(spec,transport,model=model,layout=layout,max_bytes=max_bytes)
        result=consume(blocks)
    except Exception:
        coordinator.finish(tenant,request,lease,False)
        raise
    coordinator.finish(tenant,request,lease,True)
    return result
