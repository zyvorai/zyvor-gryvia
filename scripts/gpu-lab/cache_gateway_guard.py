"""Composable authenticated upstream wrapper with admission and metrics."""
import time
class Rejected(Exception):pass
def wrap(upstream,capacity,metrics,allowed):
    def call(tenant,body):
        start=time.monotonic();status=500
        try:
            if not allowed(tenant,body["model"]):status=403;raise Rejected("model forbidden")
            with capacity.acquire(tenant) as ok:
                if not ok:status=429;raise Rejected("capacity exhausted")
                result=upstream(tenant,body);status=200;return result
        finally:metrics.observe(status,time.monotonic()-start)
    return call
