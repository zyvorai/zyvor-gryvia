"""Bounded retry for explicitly retry-safe operations."""
import time
from cache_worker_failover import candidates
from cache_retry_policy import delay
class Retryable(Exception):pass
def execute(request,workers,operation,*,attempts=3,sleep=time.sleep):
    if type(attempts) is not int or not 1<=attempts<=16:raise ValueError("invalid attempts")
    order=candidates(request,workers)[:attempts]
    for i,worker in enumerate(order):
        try:return operation(worker)
        except Retryable:
            if i+1<len(order):sleep(delay(i))
    raise Retryable("eligible workers exhausted")
