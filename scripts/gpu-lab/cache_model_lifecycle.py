"""Explicit model deployment transition policy."""
TRANSITIONS={"pending":{"loading","failed"},"loading":{"ready","failed"},"ready":{"draining","failed"},"draining":{"retired","failed"},"failed":{"pending","retired"},"retired":set()}
def transition(current,target,active_requests=0,verified=False):
    if type(active_requests) is not int or active_requests<0:raise ValueError("invalid active count")
    if target not in TRANSITIONS.get(current,set()):return False
    if target=="ready" and verified is not True:return False
    if target=="retired" and active_requests:return False
    return True
